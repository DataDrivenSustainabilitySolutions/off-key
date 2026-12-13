"""Models for direct-to-TimescaleDB collection batches and writer telemetry."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, StrEnum

from .samples import Sample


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
class SourceStampToken:
    """Tracks an HTTP timestamp_pointer value until its DB transaction commits."""

    reading_id: str
    stamp: str | int | float | None
    token_id: int


@dataclass(frozen=True, slots=True)
class CollectionWriteItem:
    """One pulled sample plus the HTTP stamp it confirms once committed."""

    sample: Sample
    stamp_token: SourceStampToken | None = None

    @property
    def reading_id(self) -> str:
        return self.sample.reading_id

    @property
    def received_at(self) -> datetime:
        return self.sample.received_at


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
