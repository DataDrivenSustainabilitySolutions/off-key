"""Status documents the collector stores on the configuration row.

The direct collector writes ``collection_status`` and ``ingress_status``
atomically in one database update. The shapes are for static typing only and
are not validated at runtime.
"""

from collections.abc import Mapping
from typing import Any, TypedDict

COLLECTION_STARTING = "starting"
COLLECTION_DISABLED = "disabled"
COLLECTION_APPLYING = "applying"
COLLECTION_APPLIED = "applied"
COLLECTION_ERROR = "error"

INGRESS_CONNECTING = "connecting"
INGRESS_APPLIED = "applied"


class CollectionDiagnosticsState(TypedDict, total=False):
    window_seconds: float
    rates: dict[str, float | None]
    last_received_at: str | None
    last_database_write_at: str | None
    original_queue: int
    original_capacity: int
    sample_slots: int
    database_queue: int
    database_capacity: int
    database_retrying: bool
    coverage_gaps: int
    last_gap_at: str | None


class CollectionWorkerState(TypedDict, total=False):
    revision: int | None
    status: str
    selected_sensors: int
    idle: bool
    checked_at: str
    counters: dict[str, Any]
    records_written: int
    # Repeats of stored samples that were not stored again.
    records_deduplicated: int
    # Samples stored a few microseconds after a different value that shared
    # their reading and event time.
    records_shifted: int
    diagnostics: CollectionDiagnosticsState
    error: str


class IngressWorkerState(TypedDict, total=False):
    revision: int
    generation: str | None
    status: str
    sources: dict[str, dict[str, Any]]
    readings: dict[str, dict[str, Any]]
    checked_at: str
    last_publish_at: str | None
    dropped: int


def is_applied(state: Mapping[str, Any], revision: int) -> bool:
    """Whether the collector has fully applied this catalogue revision."""
    return (
        state.get("revision") == revision and state.get("status") == COLLECTION_APPLIED
    )
