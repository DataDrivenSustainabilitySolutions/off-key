"""Direct-to-TimescaleDB collection pipeline for external MQTT and HTTP sources."""

from .buffer import CollectionBuffer, Observation, decode_observation
from .collector import (
    RECONNECT_CHANNEL,
    REFUSED,
    RETRY_HINT,
    SystemCollector,
)
from .diagnostics import CollectionDiagnostics
from .models import (
    CollectionWriteItem,
    HealthStatus,
    SourceStampToken,
    WriteBatch,
    WriterHealthStatus,
    WriterPerformanceMetrics,
    WriteStatus,
)
from .samples import ReadingValue, Sample
from .writer import PermanentRecordError, TelemetryWriter

__all__ = [
    "RECONNECT_CHANNEL",
    "REFUSED",
    "RETRY_HINT",
    "CollectionBuffer",
    "CollectionDiagnostics",
    "CollectionWriteItem",
    "HealthStatus",
    "Observation",
    "PermanentRecordError",
    "ReadingValue",
    "Sample",
    "SourceStampToken",
    "SystemCollector",
    "TelemetryWriter",
    "WriteBatch",
    "WriteStatus",
    "WriterHealthStatus",
    "WriterPerformanceMetrics",
    "decode_observation",
]
