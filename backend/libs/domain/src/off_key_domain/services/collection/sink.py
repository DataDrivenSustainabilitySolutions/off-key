"""Shared durable TimescaleDB commit sink for both pull and push ingestion."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.models import CollectionState, Telemetry
from sqlalchemy import and_, func, or_, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from .samples import Sample

SampleKey = tuple[str, datetime]
# A statement carries at most 32,767 bind parameters; a row binds six.
ROWS_PER_STATEMENT = 5_000


@dataclass(frozen=True)
class TelemetryCommitResult:
    """Exact row counts from one durable commit under TELEMETRY_LOG_LOCK."""

    inserted: int
    deduplicated: int
    state_rows: int


def _key(reading_id: str, timestamp: datetime) -> SampleKey:
    return (reading_id, timestamp.astimezone(UTC))


def _telemetry_row(sample: Sample) -> dict[str, object]:
    value, value_bool, value_text = sample.telemetry_columns()
    return {
        "reading_id": sample.reading_id,
        "timestamp": sample.event_time,
        "received_at": sample.received_at,
        "value": value,
        "value_bool": value_bool,
        "value_text": value_text,
    }


def _state_rank(sample: Sample) -> tuple[bool, datetime, datetime]:
    return (not sample.snapshot, sample.event_time, sample.received_at)


def _latest_state(samples: Sequence[Sample]) -> list[Sample]:
    """The newest sample per reading: live before snapshot, then by event time."""
    winners: dict[str, Sample] = {}
    for sample in samples:
        current = winners.get(sample.reading_id)
        if current is None or _state_rank(sample) > _state_rank(current):
            winners[sample.reading_id] = sample
    return list(winners.values())


async def _insert(session: AsyncSession, samples: Sequence[Sample]) -> set[SampleKey]:
    inserted: set[SampleKey] = set()
    for start in range(0, len(samples), ROWS_PER_STATEMENT):
        stmt = (
            insert(Telemetry)
            .values(
                [
                    _telemetry_row(sample)
                    for sample in samples[start : start + ROWS_PER_STATEMENT]
                ]
            )
            .on_conflict_do_nothing(index_elements=["reading_id", "timestamp"])
            .returning(Telemetry.reading_id, Telemetry.timestamp)
        )
        inserted.update(
            _key(reading_id, timestamp)
            for reading_id, timestamp in (await session.execute(stmt)).all()
        )
    return inserted


class TelemetrySink:
    """Commits samples to history and latest reading state in one transaction.

    Pull collection (TelemetryWriter) and push ingestion (PushIngestService)
    both write through here, so every row observes TELEMETRY_LOG_LOCK
    commit-order visibility for RADAR, the same deduplication, and the same
    monotonic ``collection_state`` update.
    """

    @staticmethod
    async def write_in_transaction(
        session: AsyncSession, samples: Sequence[Sample]
    ) -> TelemetryCommitResult:
        """Write ``samples`` inside the caller's transaction.

        The caller owns commit and rollback, so push ingestion can store its
        idempotency key atomically with the samples.
        """
        history: dict[SampleKey, Sample] = {}
        repeated = 0
        for sample in samples:
            if sample.snapshot:
                continue
            key = _key(sample.reading_id, sample.event_time)
            if key in history:
                repeated += 1
                continue
            history[key] = sample

        inserted_keys: set[SampleKey] = set()
        if history:
            # Log positions are taken under this lock until transaction commit.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": TELEMETRY_LOG_LOCK},
            )
            inserted_keys = await _insert(session, list(history.values()))

        def stored(sample: Sample) -> bool:
            if sample.snapshot:
                return True
            key = _key(sample.reading_id, sample.event_time)
            return history.get(key) is sample and key in inserted_keys

        state = _latest_state([sample for sample in samples if stored(sample)])
        if state:
            await session.execute(_state_upsert(state))
        return TelemetryCommitResult(
            inserted=len(inserted_keys),
            deduplicated=repeated + len(history) - len(inserted_keys),
            state_rows=len(state),
        )


def _state_upsert(samples: Sequence[Sample]):
    """One row per reading; a batch names far fewer readings than rows."""
    stmt = insert(CollectionState).values(
        [
            {
                "reading_id": sample.reading_id,
                "value": sample.value,
                "received_at": sample.received_at,
                "event_time": sample.event_time,
                "is_snapshot": sample.snapshot,
            }
            for sample in samples
        ]
    )
    incoming_time = func.coalesce(stmt.excluded.event_time, stmt.excluded.received_at)
    current_time = func.coalesce(
        CollectionState.event_time, CollectionState.received_at
    )
    return stmt.on_conflict_do_update(
        index_elements=["reading_id"],
        set_={
            key: getattr(stmt.excluded, key)
            for key in ("value", "received_at", "event_time", "is_snapshot")
        },
        where=or_(
            and_(
                CollectionState.is_snapshot.is_(True),
                stmt.excluded.is_snapshot.is_(False),
            ),
            and_(
                or_(
                    CollectionState.is_snapshot.is_(True),
                    stmt.excluded.is_snapshot.is_(False),
                ),
                incoming_time >= current_time,
            ),
        ),
    )
