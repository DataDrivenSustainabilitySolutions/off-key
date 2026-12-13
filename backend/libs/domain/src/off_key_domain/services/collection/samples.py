"""The one typed sample every ingestion path commits: MQTT, HTTP pull and push."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

ReadingValue = float | bool | str
TelemetryColumns = tuple[float | None, bool | None, str | None]


@dataclass(frozen=True, slots=True)
class Sample:
    """One decoded observation of a reading, ready to commit.

    A snapshot (an MQTT retained message, or a value the policy keeps only as
    the latest state) updates ``collection_state`` and never enters history.
    """

    reading_id: str
    value: ReadingValue
    event_time: datetime
    received_at: datetime
    snapshot: bool = False

    def telemetry_columns(self) -> TelemetryColumns:
        """The value in the telemetry columns: number, boolean, text."""
        if isinstance(self.value, bool):
            return None, self.value, None
        if isinstance(self.value, str):
            return None, None, self.value
        return float(self.value), None, None
