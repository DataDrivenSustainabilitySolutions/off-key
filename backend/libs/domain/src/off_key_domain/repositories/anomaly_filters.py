"""Which alarms a reporting query selects."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class AnomalyFilters:
    """An alarm matches when it touches a reading of `scope`, and of `reading`."""

    scope: frozenset[str] | None = None
    reading: frozenset[str] | None = None
    service_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    max_p_value: float | None = None
