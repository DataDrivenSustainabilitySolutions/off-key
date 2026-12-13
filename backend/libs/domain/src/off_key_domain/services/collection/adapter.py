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
    received_at: datetime | None = None
    is_snapshot: bool = False

    def telemetry_row(self) -> dict[str, object] | None:
        """Typed telemetry row for hypertable storage (number, boolean, or text)."""
        if self.is_snapshot:
            return None
        receipt = self.received_at or self.timestamp
        if isinstance(self.value, bool):
            return {
                "reading_id": self.reading_id,
                "timestamp": self.timestamp,
                "received_at": receipt,
                "value": None,
                "value_bool": self.value,
                "value_text": None,
            }
        if isinstance(self.value, int | float):
            return {
                "reading_id": self.reading_id,
                "timestamp": self.timestamp,
                "received_at": receipt,
                "value": float(self.value),
                "value_bool": None,
                "value_text": None,
            }
        if isinstance(self.value, str):
            return {
                "reading_id": self.reading_id,
                "timestamp": self.timestamp,
                "received_at": receipt,
                "value": None,
                "value_bool": None,
                "value_text": self.value,
            }
        return None

    def state_row(self) -> dict[str, object]:
        """Latest-value row for collection_state upsert."""
        receipt = self.received_at or self.timestamp
        return {
            "reading_id": self.reading_id,
            "value": self.value,
            "received_at": receipt,
            "event_time": self.timestamp,
            "is_snapshot": self.is_snapshot,
        }


@runtime_checkable
class IngestionAdapter(Protocol):
    """Minimal contract shared across pull (MQTT/HTTP) and push (HTTP/OTLP) adapters."""

    protocol: str
    mode: Literal["pull", "push"]
