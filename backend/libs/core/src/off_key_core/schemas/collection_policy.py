"""Explicit opt-in policies and bounded scalar values shared by ingestion."""

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

CollectionMode = Literal["off", "original", "sample"]

# Recording modes each source protocol can honor durably.
SUPPORTED_COLLECTION_MODES: Final[dict[str, tuple[CollectionMode, ...]]] = {
    "mqtt": ("off", "original", "sample"),
    "http": ("off", "sample"),
    "push": ("off", "original"),
}

# Shared live-intake event-time acceptance bounds and clock-skew guard so RADAR's
# chunk-pruned log reader provably retains every committed live row.
DEFAULT_INGEST_MAX_PAST_SECONDS: Final[float] = 3600.0
# How far behind receipt an event time may lie. Core intake rejects older events
# and RADAR's log reader looks back this far, so both take it from core's setting.
IngestMaxPastSeconds = Annotated[float, Field(ge=60.0, le=2_592_000.0)]
DEFAULT_INGEST_MAX_FUTURE_SECONDS: Final[float] = 300.0
CLOCK_SKEW_MARGIN_SECONDS: Final[float] = 60.0


class CollectionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: CollectionMode = "off"
    interval_seconds: int = Field(default=10, ge=1, le=3600)

    @property
    def cadence(self) -> int | None:
        return self.interval_seconds if self.mode == "sample" else None
