"""Bounded, thread-safe admission, latest-observation sampling and gap telemetry."""

import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import UTC, datetime

from off_key_core.schemas.collection_policy import (
    DEFAULT_INGEST_MAX_FUTURE_SECONDS,
    DEFAULT_INGEST_MAX_PAST_SECONDS,
)
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    SystemCollectionStream,
)
from off_key_core.utils.payload_decode import MAX_PAYLOAD_BYTES, PayloadDecoder

from .models import (
    CollectionStateUpdate,
    CollectionWriteItem,
    SourceStampToken,
    TelemetryRecord,
)
from .policy import RecordingPolicyEvaluator


@dataclass(frozen=True, slots=True)
class Observation:
    stream: SystemCollectionStream
    value: float | bool | str
    received_at: datetime
    snapshot: bool
    stamp_token: SourceStampToken | None = None
    event_time: datetime | None = None

    def to_write_item(self) -> CollectionWriteItem:
        """Build the atomic telemetry + collection_state write item."""
        event_at = self.event_time or self.received_at
        telemetry: TelemetryRecord | None = None
        if not self.snapshot:
            if self.stream.value_type == "number":
                telemetry = TelemetryRecord(
                    reading_id=self.stream.reading_id,
                    timestamp=event_at,
                    received_at=self.received_at,
                    value=float(self.value),
                    created=datetime.now(UTC),
                )
            elif self.stream.value_type == "boolean":
                telemetry = TelemetryRecord(
                    reading_id=self.stream.reading_id,
                    timestamp=event_at,
                    received_at=self.received_at,
                    value=None,
                    value_bool=bool(self.value),
                    created=datetime.now(UTC),
                )
            else:
                telemetry = TelemetryRecord(
                    reading_id=self.stream.reading_id,
                    timestamp=event_at,
                    received_at=self.received_at,
                    value=None,
                    value_text=str(self.value),
                    created=datetime.now(UTC),
                )
        state = CollectionStateUpdate(
            reading_id=self.stream.reading_id,
            value=self.value,
            received_at=self.received_at,
            event_time=event_at,
            is_snapshot=self.snapshot,
        )
        return CollectionWriteItem(
            telemetry=telemetry,
            state=state,
            stamp_token=self.stamp_token,
        )


def decode_observation(
    stream: SystemCollectionStream,
    payload: bytes | str,
    received_at: datetime,
    *,
    retained: bool = False,
    stamp_token: SourceStampToken | None = None,
    event_time: datetime | None = None,
) -> Observation:
    raw = payload.encode("utf-8") if isinstance(payload, str) else payload
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError("Payload exceeds maximum allowed size")
    value = PayloadDecoder(raw).value(stream.definition)
    return Observation(
        stream,
        value,
        received_at,
        retained,
        stamp_token,
        event_time=event_time or received_at,
    )


class CollectionBuffer:
    """Thread-safe ingestion buffer with bounded original queue and latest sampling."""

    def __init__(
        self,
        original_capacity: int = 10_000,
        *,
        max_past_seconds: float = DEFAULT_INGEST_MAX_PAST_SECONDS,
        max_future_seconds: float = DEFAULT_INGEST_MAX_FUTURE_SECONDS,
    ):
        self._lock = threading.Lock()
        self._streams: dict[str, SystemCollectionStream] = {}
        self._protocols: dict[str, str] = {}
        self._evaluator = RecordingPolicyEvaluator(
            max_past_seconds=max_past_seconds,
            max_future_seconds=max_future_seconds,
        )
        self._latest: dict[str, Observation] = {}
        self._deadlines: dict[str, float] = {}
        self._original: deque[Observation] = deque()
        self._capacity = original_capacity
        self._enabled = False
        self.counters: Counter[str] = Counter()
        self.last_received_at: datetime | None = None
        self.last_gap_at: datetime | None = None
        self._gap_readings: Counter[str] = Counter()

    def pause(self) -> list[SourceStampToken]:
        """Disable admission and return any dropped in-buffer stamp tokens."""
        with self._lock:
            self._enabled = False
            tokens = [
                obs.stamp_token
                for obs in (*self._latest.values(), *self._original)
                if obs.stamp_token is not None
            ]
            self._latest.clear()
            self._original.clear()
            return tokens

    def configure(
        self, catalog: SystemCollectionDefinition, *, now: float | None = None
    ) -> list[SourceStampToken]:
        """Load selected streams and reset deadlines; returns cleared stamp tokens."""
        now = time.monotonic() if now is None else now
        with self._lock:
            tokens = [
                obs.stamp_token
                for obs in (*self._latest.values(), *self._original)
                if obs.stamp_token is not None
            ]
            self._streams = {
                stream.reading_id: stream
                for stream in catalog.streams(selected_only=True)
            }
            self._protocols = {
                conn.id: conn.protocol for conn in catalog.document.connections
            }
            self._latest.clear()
            self._original.clear()
            self._deadlines = {
                reading_id: now + (stream.policy.cadence or 1)
                for reading_id, stream in self._streams.items()
            }
            self._enabled = True
            return tokens

    def receive(
        self,
        reading_id: str,
        payload: bytes | str,
        received_at: datetime,
        *,
        retained: bool = False,
        stamp_token: SourceStampToken | None = None,
        event_time: datetime | None = None,
    ) -> bool:
        """Admit one raw observation from a source worker thread.

        Returns True when the observation was accepted into the buffer (or
        coalesced into a latest slot), False when rejected or dropped.
        """
        with self._lock:
            self.counters["received"] += 1
            self.last_received_at = datetime.now(UTC)
            stream = self._streams.get(reading_id) if self._enabled else None
            if stream is None:
                self.counters["unselected"] += 1
                return False
            try:
                observation = decode_observation(
                    stream,
                    payload,
                    received_at,
                    retained=retained,
                    stamp_token=stamp_token,
                    event_time=event_time,
                )
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                self.counters["invalid"] += 1
                return False
            protocol = self._protocols.get(stream.source_id, "mqtt")
            decision = self._evaluator.evaluate(
                protocol=protocol,
                policy=stream.policy,
                event_time=observation.event_time or observation.received_at,
                received_at=observation.received_at,
                collection_enabled=True,
                is_snapshot=observation.snapshot,
            )
            if decision.action == "reject":
                self.counters[decision.reason or "rejected"] += 1
                return False
            if decision.action == "state_only":
                self.counters["snapshots"] += 1
            if decision.action == "record":
                if len(self._original) >= self._capacity:
                    self.counters["overload_dropped"] += 1
                    self.counters["coverage_gaps"] += 1
                    self.last_gap_at = received_at
                    self._gap_readings[reading_id] += 1
                    return False
                self._original.append(observation)
                return True
            previous = self._latest.get(reading_id)
            if previous is not None:
                if (
                    observation.snapshot and not previous.snapshot
                ) or observation.received_at < previous.received_at:
                    self.counters["stale"] += 1
                    return False
                self.counters["coalesced"] += 1
            self._latest[reading_id] = observation
            return True

    def take(self, *, now: float | None = None, limit: int = 500) -> list[Observation]:
        now = time.monotonic() if now is None else now
        result: list[Observation] = []
        with self._lock:
            if not self._enabled:
                return result
            for reading_id in list(self._latest):
                if len(result) >= limit:
                    break
                if now >= self._deadlines[reading_id]:
                    observation = self._latest.pop(reading_id)
                    result.append(observation)
                    self._deadlines[reading_id] = now + (
                        observation.stream.policy.cadence or 1
                    )
            while self._original and len(result) < limit:
                result.append(self._original.popleft())
            self.counters["accepted"] += len(result)
        return result

    def metrics(self) -> dict:
        with self._lock:
            return {
                **self.counters,
                "sample_slots": len(self._latest),
                "original_queue": len(self._original),
                "original_capacity": self._capacity,
                "coverage_gaps": self.counters.get("coverage_gaps", 0),
                "last_gap_at": self.last_gap_at.isoformat()
                if self.last_gap_at
                else None,
            }
