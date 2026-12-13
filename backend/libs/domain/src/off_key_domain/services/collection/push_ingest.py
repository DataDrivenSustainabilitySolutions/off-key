"""Durable HTTP push ingestion with ack-after-commit, idempotency, and backpressure."""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from off_key_core.db.collection_runtime import read_collection_runtime
from off_key_core.db.ingest import IngestIdempotencyKey, IngestToken
from off_key_core.db.locks import INGEST_IDEMPOTENCY_LOCK
from off_key_core.db.maintenance import (
    DeploymentInProgressError,
    require_application_writes,
)
from off_key_core.db.system import SystemConfiguration
from off_key_core.schemas.system import SystemDocument
from off_key_core.utils.payload_decode import _scalar
from off_key_core.utils.timestamps import parse_event_timestamp
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from ...config.system_live import SystemLiveSettings, get_system_live_settings
from ...errors import (
    BackpressureError,
    ConflictError,
    PayloadTooLargeError,
    ValidationError,
)
from ..catalogue.system_collection import SystemCollectionService
from .adapter import IngestionSample
from .policy import RecordingPolicyEvaluator
from .sink import TelemetrySink

_IDEMPOTENCY_TTL = timedelta(hours=24)
_MAX_REJECTION_DETAILS = 50
_TRANSIENT_SQLSTATES = {"55P03", "57014", "53300", "53200", "53100"}


class PushRejection(BaseModel):
    index: int
    reason: str


class PushIngestResponse(BaseModel):
    """Ack returned strictly after durable PostgreSQL commit."""

    accepted: int
    deduplicated: int
    rejected: int
    idempotency_replayed: bool = False
    errors: list[PushRejection] = Field(default_factory=list)


class PushIngestGate:
    """Process-wide bounded concurrency gate failing fast with 503 under pressure."""

    def __init__(self, *, max_inflight: int, acquire_timeout: float) -> None:
        self._semaphore = asyncio.Semaphore(max_inflight)
        self._acquire_timeout = acquire_timeout

    @asynccontextmanager
    async def slot(self):
        try:
            await asyncio.wait_for(
                self._semaphore.acquire(), timeout=self._acquire_timeout
            )
        except TimeoutError as exc:
            raise BackpressureError(
                "Push ingestion is busy. Retry after a short delay.",
                retry_after=5,
            ) from exc
        try:
            yield
        finally:
            self._semaphore.release()


def _parse_timestamp(raw: Any, fallback: datetime) -> datetime:
    if raw is None:
        return fallback
    return parse_event_timestamp(raw)


def _is_transient_db_error(exc: Exception) -> bool:
    if isinstance(
        exc, (OperationalError, InterfaceError, PoolTimeoutError, TimeoutError)
    ):
        return True
    if isinstance(exc, DBAPIError):
        state = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", "")
        if state in _TRANSIENT_SQLSTATES or str(state).startswith("08"):
            return True
    return False


def _canonical_batch_hash(
    connection_id: str,
    samples: list[dict[str, Any]],
) -> str:
    normalized = []
    for item in samples:
        ts = item.get("timestamp")
        ts_repr = ts.isoformat() if isinstance(ts, datetime) else ts
        normalized.append(
            {
                "reading_id": item.get("reading_id"),
                "metric": item.get("metric"),
                "otlp_series_key": item.get("otlp_series_key"),
                "service_name": item.get("service_name"),
                "value": item.get("value"),
                "timestamp": ts_repr,
                "_rejection_reason": item.get("_rejection_reason"),
            }
        )
    raw = json.dumps(
        {"connection_id": connection_id, "samples": normalized},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class PushIngestService:
    """Durable push ingestion adapter committing directly through TelemetrySink."""

    protocol = "push"
    mode = "push"

    def __init__(
        self,
        session: AsyncSession,
        *,
        gate: PushIngestGate | None = None,
        settings: SystemLiveSettings | None = None,
    ) -> None:
        self.session = session
        self.settings = settings or get_system_live_settings()
        self.gate = gate or PushIngestGate(
            max_inflight=self.settings.PUSH_INGEST_MAX_INFLIGHT,
            acquire_timeout=self.settings.PUSH_INGEST_QUEUE_TIMEOUT_SECONDS,
        )
        self._evaluator = RecordingPolicyEvaluator(
            max_past_seconds=self.settings.INGEST_MAX_PAST_SECONDS,
            max_future_seconds=self.settings.INGEST_MAX_FUTURE_SECONDS,
        )

    async def _load_source_streams(self, connection_id: str):
        """Return active reading definitions scoped strictly to ``connection_id``."""
        runtime = await read_collection_runtime(self.session)
        definition = runtime.catalog
        if not definition.document.connections:
            config_row = await self.session.get(SystemConfiguration, 1)
            if config_row is not None:
                document = SystemDocument.model_validate(config_row.document)
                definition = SystemCollectionService.project(document, definition)
        by_id: dict[str, Any] = {}
        by_topic: dict[str, list[Any]] = {}
        for stream in definition.streams(selected_only=False):
            if stream.source_id != connection_id:
                continue
            by_id[stream.definition.id] = stream
            by_topic.setdefault(stream.definition.topic, []).append(stream)
        return by_id, by_topic

    @staticmethod
    def _lookup_by_topic(
        key: str, by_topic: dict[str, list[Any]]
    ) -> tuple[Any | None, str | None]:
        matches = by_topic.get(key)
        if not matches:
            return None, "unknown_reading"
        if len(matches) > 1:
            return None, "ambiguous_metric"
        return matches[0], None

    def _resolve_stream(
        self,
        item: dict[str, Any],
        by_id: dict[str, Any],
        by_topic: dict[str, list[Any]],
    ) -> tuple[Any | None, str | None]:
        reading_id = item.get("reading_id")
        if reading_id is not None:
            if not isinstance(reading_id, str) or not reading_id.strip():
                return None, "invalid_reading_id"
            stream = by_id.get(reading_id.strip())
            return (stream, None) if stream is not None else (None, "unknown_reading")

        otlp_key = item.get("otlp_series_key")
        if isinstance(otlp_key, str) and otlp_key.strip():
            # OTLP series keys carry full resource/host/attribute dimensions;
            # match strictly so two hosts or attribute sets never conflate.
            return self._lookup_by_topic(otlp_key.strip(), by_topic)

        metric = item.get("metric")
        if not isinstance(metric, str) or not metric.strip():
            return None, "missing_reading_or_metric"
        service_name = item.get("service_name")
        key = (
            f"{service_name.strip()}/{metric.strip()}"
            if isinstance(service_name, str) and service_name.strip()
            else metric.strip()
        )
        return self._lookup_by_topic(key, by_topic)

    async def ingest_batch(
        self,
        token: IngestToken,
        samples: list[dict[str, Any]],
        *,
        idempotency_key: str | None = None,
    ) -> PushIngestResponse:
        """Validate, deduplicate, commit durably to TimescaleDB, and ack."""
        if not self.settings.SYSTEM_COLLECTION_ENABLED:
            raise BackpressureError(
                "Collection is disabled by operator configuration.",
                retry_after=30,
            )
        limit = self.settings.PUSH_INGEST_MAX_BATCH_SIZE
        if len(samples) > limit:
            raise PayloadTooLargeError(f"Batch exceeds the limit of {limit} samples.")
        if idempotency_key is not None:
            idempotency_key = idempotency_key.strip()
            if not idempotency_key or len(idempotency_key) > 128:
                raise ValidationError(
                    "Idempotency-Key must be between 1 and 128 characters."
                )

        async with self.gate.slot():
            try:
                return await self._commit_batch(
                    token, samples, idempotency_key=idempotency_key
                )
            except DeploymentInProgressError as exc:
                raise BackpressureError(
                    "Application writes are paused for maintenance. Retry shortly.",
                    retry_after=5,
                ) from exc
            except Exception as exc:
                if _is_transient_db_error(exc):
                    await self.session.rollback()
                    raise BackpressureError(
                        "Database is temporarily unavailable or overloaded. "
                        "Retry shortly.",
                        retry_after=5,
                    ) from exc
                raise

    async def _lock_idempotency_key(
        self, token_id: str, idempotency_key: str | None
    ) -> None:
        if idempotency_key is None:
            return
        bind = self.session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(:ns, hashtext(:claim_key))"),
                {
                    "ns": INGEST_IDEMPOTENCY_LOCK,
                    "claim_key": f"{token_id}:{idempotency_key}",
                },
            )

    async def _check_idempotency(
        self,
        token: IngestToken,
        samples: list[dict[str, Any]],
        idempotency_key: str | None,
        now: datetime,
    ) -> tuple[str | None, PushIngestResponse | None]:
        if idempotency_key is None:
            return None, None
        request_hash = _canonical_batch_hash(token.connection_id, samples)
        existing = await self.session.scalar(
            select(IngestIdempotencyKey).where(
                IngestIdempotencyKey.token_id == token.id,
                IngestIdempotencyKey.idempotency_key == idempotency_key,
                IngestIdempotencyKey.expires_at > now,
            )
        )
        if existing is None:
            return request_hash, None
        if existing.request_hash != request_hash:
            raise ConflictError(
                "Idempotency-Key was already used with a different payload."
            )
        cached = PushIngestResponse.model_validate(existing.response_json)
        return request_hash, cached.model_copy(update={"idempotency_replayed": True})

    @staticmethod
    def _sample_timestamp(
        raw_ts: Any,
        reading_id: str,
        now: datetime,
        seen_fallback_us: dict[str, int],
    ) -> datetime:
        if raw_ts is not None:
            return _parse_timestamp(raw_ts, now)
        base_us = int(now.timestamp() * 1_000_000)
        last_us = seen_fallback_us.get(reading_id, base_us - 1)
        ts_us = max(base_us, last_us + 1)
        seen_fallback_us[reading_id] = ts_us
        return datetime.fromtimestamp(ts_us / 1_000_000, tz=UTC)

    def _normalize_sample(
        self,
        item: Any,
        by_id: dict[str, Any],
        by_topic: dict[str, list[Any]],
        now: datetime,
        seen_fallback_us: dict[str, int],
    ) -> tuple[IngestionSample | None, str | None]:
        if not isinstance(item, dict):
            return None, "invalid_sample"
        pre_rejected = item.get("_rejection_reason")
        if isinstance(pre_rejected, str) and pre_rejected:
            return None, pre_rejected
        stream, err = self._resolve_stream(item, by_id, by_topic)
        if err is not None or stream is None:
            return None, err or "unknown_reading"
        if "value" not in item:
            return None, "missing_value"
        try:
            value = _scalar(item["value"], stream.value_type)
        except ValueError:
            return None, "invalid_value"
        try:
            ts = self._sample_timestamp(
                item.get("timestamp"), stream.definition.id, now, seen_fallback_us
            )
        except (ValueError, OverflowError, OSError):
            return None, "invalid_timestamp"

        decision = self._evaluator.evaluate(
            protocol=self.protocol,
            policy=stream.policy,
            event_time=ts,
            received_at=now,
            collection_enabled=self.settings.SYSTEM_COLLECTION_ENABLED,
            is_snapshot=False,
        )
        if decision.action == "reject":
            return None, decision.reason or "recording_disabled"
        return (
            IngestionSample(
                reading_id=stream.definition.id,
                timestamp=ts,
                received_at=now,
                value=value,
                is_snapshot=decision.action == "state_only",
            ),
            None,
        )

    def _prepare_rows(
        self,
        samples: list[dict[str, Any]],
        by_id: dict[str, Any],
        by_topic: dict[str, list[Any]],
        now: datetime,
    ) -> tuple[
        list[dict[str, object]],
        list[dict[str, object]],
        int,
        int,
        list[PushRejection],
    ]:
        telemetry_rows: list[dict[str, object]] = []
        state_rows: list[dict[str, object]] = []
        errors: list[PushRejection] = []
        rejected = 0
        non_numeric_accepted = 0
        seen_fallback_us: dict[str, int] = {}

        for idx, item in enumerate(samples):
            sample, reason = self._normalize_sample(
                item, by_id, by_topic, now, seen_fallback_us
            )
            if reason is not None or sample is None:
                rejected += 1
                if len(errors) < _MAX_REJECTION_DETAILS:
                    errors.append(
                        PushRejection(index=idx, reason=reason or "invalid_sample")
                    )
                continue
            t_row = sample.telemetry_row()
            if t_row is not None:
                telemetry_rows.append(t_row)
            else:
                non_numeric_accepted += 1
            state_rows.append(sample.state_row())

        return (
            telemetry_rows,
            state_rows,
            non_numeric_accepted,
            rejected,
            errors,
        )

    async def _commit_batch(
        self,
        token: IngestToken,
        samples: list[dict[str, Any]],
        *,
        idempotency_key: str | None,
    ) -> PushIngestResponse:
        await require_application_writes(self.session)

        # Bound DB wait time during lock contention so callers get a crisp 503.
        bind = self.session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            await self.session.execute(text("SET LOCAL lock_timeout = '3000ms'"))
            await self.session.execute(text("SET LOCAL statement_timeout = '5000ms'"))

        # Serialize concurrent retries sharing the same (token_id, idempotency_key)
        # strictly before checking idempotency and before TELEMETRY_LOG_LOCK.
        await self._lock_idempotency_key(token.id, idempotency_key)

        now = datetime.now(UTC)
        request_hash, replayed = await self._check_idempotency(
            token, samples, idempotency_key, now
        )
        if replayed is not None:
            return replayed

        by_id, by_topic = await self._load_source_streams(token.connection_id)
        (
            telemetry_rows,
            state_rows,
            non_numeric_accepted,
            rejected,
            errors,
        ) = self._prepare_rows(samples, by_id, by_topic, now)

        commit_result = await TelemetrySink.write_in_transaction(
            self.session, telemetry_rows, state_rows
        )
        response = PushIngestResponse(
            accepted=commit_result.inserted + non_numeric_accepted,
            deduplicated=commit_result.deduplicated,
            rejected=rejected,
            idempotency_replayed=False,
            errors=errors,
        )

        if idempotency_key is not None and request_hash is not None:
            await self.session.execute(
                delete(IngestIdempotencyKey).where(
                    IngestIdempotencyKey.token_id == token.id,
                    IngestIdempotencyKey.expires_at <= now,
                )
            )
            self.session.add(
                IngestIdempotencyKey(
                    token_id=token.id,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response.model_dump(mode="json"),
                    created_at=now,
                    expires_at=now + _IDEMPOTENCY_TTL,
                )
            )

        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            if idempotency_key is not None:
                _, fallback = await self._check_idempotency(
                    token, samples, idempotency_key, datetime.now(UTC)
                )
                if fallback is not None:
                    return fallback
            raise
        return response
