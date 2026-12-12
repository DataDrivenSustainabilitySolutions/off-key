"""Earned ingestion adapter seam shared by MQTT pull, HTTP pull, and HTTP push."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class IngestionSample:
    """Normalized reading observation ready for durable TimescaleDB commit."""

    reading_id: str
    timestamp: datetime
    value: Any
    is_snapshot: bool = False

    def telemetry_row(self) -> dict[str, object] | None:
        """Numeric telemetry row for hypertable storage, or None for non-numeric state."""
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            return None
        return {
            "reading_id": self.reading_id,
            "timestamp": self.timestamp,
            "value": float(self.value),
        }

    def state_row(self) -> dict[str, object]:
        """Latest-value row for collection_state upsert."""
        return {
            "reading_id": self.reading_id,
            "value": self.value,
            "received_at": self.timestamp,
            "is_snapshot": self.is_snapshot,
        }


@runtime_checkable
class IngestionAdapter(Protocol):
    """Minimal contract shared across pull (MQTT/HTTP) and push (HTTP/OTLP) adapters."""

    protocol: str
    mode: Literal["pull", "push"]
