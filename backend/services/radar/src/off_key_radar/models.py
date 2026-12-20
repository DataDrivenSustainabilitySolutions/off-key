"""
Database models for the RADAR service.

Results, messages and health snapshots exchanged between RADAR components.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

# Detector context keys, in precedence order, and the phase that scores live data.
INFERENCE_PHASES = {
    "static_conformal": "ready",
    "adaptive_stream": "operational",
    "component_graph": "operational",
}
HELD_BACK_PHASE = "held_back"


def strategy_context_key(context: dict[str, Any] | None) -> str | None:
    """Return the detector context key a result carries, if any."""
    context = context or {}
    return next(
        (key for key in INFERENCE_PHASES if isinstance(context.get(key), dict)), None
    )


def inference_key(context: dict[str, Any] | None) -> str | None:
    """Return the detector context key of an inference result, if it is one."""
    context = context or {}
    key = strategy_context_key(context)
    if key is not None and context[key].get("phase") == INFERENCE_PHASES[key]:
        return key
    return None


def is_inference(context: dict[str, Any] | None) -> bool:
    return inference_key(context) is not None


def is_held_back(context: dict[str, Any] | None) -> bool:
    """A Gate held the observation back: processed as designed, not scored."""
    context = context or {}
    key = strategy_context_key(context)
    return key is not None and context[key].get("phase") == HELD_BACK_PHASE


@dataclass
class AnomalyResult:
    """Data class for anomaly detection results"""

    anomaly_score: float
    is_anomaly: bool
    severity: str
    timestamp: datetime
    model_info: dict[str, Any]
    raw_data: dict[str, Any]
    processed_features: dict[str, Any] | None = None
    topic: str | None = None
    charger_id: str | None = None
    context: dict[str, Any] | None = None
    # The catalogue readings the observation was formed from, in input order,
    # with the time of the value each one contributed.
    readings: dict[str, datetime] = field(default_factory=dict)

    @property
    def should_persist(self) -> bool:
        """One eligibility rule shared by ingestion and persistence."""
        return self.is_anomaly or is_inference(self.context)


@dataclass(frozen=True)
class Reading:
    """One value of a bound reading, as the telemetry log hands it over."""

    reading_id: str
    value: float | bool | str | None
    received_at: datetime
    # The monitor's receipt clock when the reading was received.
    received_monotonic: float
    # Canonical event_time (when measured at the source; defaults to received_at).
    event_at: datetime | None = None
    # The reading's telemetry log position, when it came from the log.
    log_seq: int | None = None
    # Its step refreshes the diagnostic observation however recently the last
    # one was sampled: the last reading of a full log read, and every reading
    # of the log's tail, so a burst never leaves the observation on its first
    # step.
    sample: bool = False

    @property
    def effective_event_at(self) -> datetime:
        return self.event_at if self.event_at is not None else self.received_at


@dataclass
class HealthStatus:
    """Data class for service health status"""

    status: str  # healthy, degraded, failed, unknown
    timestamp: datetime
    components: dict[str, dict[str, Any]]
    metrics: dict[str, Any]
    active_alerts: list[str]
    uptime_seconds: float
