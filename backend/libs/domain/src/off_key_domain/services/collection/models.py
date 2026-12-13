"""Models for direct-to-TimescaleDB collection batches and writer telemetry."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, StrEnum
from typing import Any


class HealthStatus(StrEnum):
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    DEGRADED = "degraded"


class WriteStatus(Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    FAILED = "failed"
    RETRYING = "retrying"


@dataclass(frozen=True, slots=True)
class WriterPerformanceMetrics:
    total_records_received: int
    total_records_written: int
    total_records_failed: int
    total_records_rejected: int
    total_batches_processed: int
    total_batches_failed: int
    batch_success_rate: float
    average_write_latency: float
    pending_batch_size: int
    processing_batches_count: int
    failed_batches_count: int


@dataclass(frozen=True, slots=True)
class WriterHealthStatus:
    status: HealthStatus
    performance: WriterPerformanceMetrics


@dataclass(frozen=True, slots=True)
class TelemetryRecord:
    reading_id: str
    timestamp: datetime
    value: float | None
    created: datetime
    received_at: datetime | None = None
    value_bool: bool | None = None
    value_text: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "reading_id": self.reading_id,
            "timestamp": self.timestamp,
            "value": self.value,
            "value_bool": self.value_bool,
            "value_text": self.value_text,
            "received_at": self.received_at or self.timestamp,
            "created": self.created,
        }


@dataclass(frozen=True, slots=True)
class CollectionStateUpdate:
    reading_id: str
    value: Any
    received_at: datetime
    is_snapshot: bool
    event_time: datetime | None = None

    @property
    def event_at(self) -> datetime:
        """When the value was measured, or received when the source gave no time."""
        return self.event_time or self.received_at

    def to_dict(self) -> dict[str, object]:
        return {
            "reading_id": self.reading_id,
            "value": self.value,
            "received_at": self.received_at,
            "event_time": self.event_at,
            "is_snapshot": self.is_snapshot,
        }


@dataclass(frozen=True, slots=True)
class SourceStampToken:
    """Tracks an HTTP timestamp_pointer value until its DB transaction commits."""

    reading_id: str
    stamp: str | int | float | None
    token_id: int


@dataclass(frozen=True, slots=True)
class CollectionWriteItem:
    """One atomic unit of persistence: optional numeric telemetry plus latest state."""

    telemetry: TelemetryRecord | None
    state: CollectionStateUpdate
    stamp_token: SourceStampToken | None = None

    @property
    def reading_id(self) -> str:
        return self.state.reading_id

    @property
    def received_at(self) -> datetime:
        return self.state.received_at


@dataclass(slots=True)
class WriteBatch:
    items: list[CollectionWriteItem] = field(default_factory=list)
    status: WriteStatus = WriteStatus.PENDING
    last_error: str | None = None
    failure_counted: bool = False
    isolate_records: bool = False

    def add_item(self, item: CollectionWriteItem) -> None:
        self.items.append(item)

    def size(self) -> int:
        return len(self.items)

    def reading_ids(self) -> set[str]:
        return {item.reading_id for item in self.items}
