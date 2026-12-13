"""Direct-to-TimescaleDB collection pipeline for external MQTT and HTTP sources."""

from .buffer import CollectionBuffer, Observation, decode_observation
from .collector import (
    CREDENTIAL_REFRESH_CHANNEL,
    RECONNECT_CHANNEL,
    REFUSED,
    RETRY_HINT,
    SystemCollector,
)
from .diagnostics import CollectionDiagnostics
from .models import (
    CollectionStateUpdate,
    CollectionWriteItem,
    HealthStatus,
    SourceStampToken,
    TelemetryRecord,
    WriteBatch,
    WriterHealthStatus,
    WriterPerformanceMetrics,
    WriteStatus,
)
from .writer import PermanentRecordError, TelemetryWriter

__all__ = [
    "CREDENTIAL_REFRESH_CHANNEL",
    "RECONNECT_CHANNEL",
    "REFUSED",
    "RETRY_HINT",
    "CollectionBuffer",
    "CollectionDiagnostics",
    "CollectionStateUpdate",
    "CollectionWriteItem",
    "HealthStatus",
    "Observation",
    "PermanentRecordError",
    "SourceStampToken",
    "SystemCollector",
    "TelemetryRecord",
    "TelemetryWriter",
    "WriteBatch",
    "WriteStatus",
    "WriterHealthStatus",
    "WriterPerformanceMetrics",
    "decode_observation",
]
