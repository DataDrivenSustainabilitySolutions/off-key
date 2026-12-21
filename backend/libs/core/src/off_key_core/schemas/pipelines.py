"""Shared monitor binding, history, and workspace schemas."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .public_names import public

# Detectors whose evidence may be stored per observation.
MAX_DETECTORS = 4

StreamValueType = Literal["number", "boolean", "text", "identifier"]


class PipelineModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class BoundInput(PipelineModel):
    slot_id: str
    reading_id: str
    entity_id: str
    accepted_topic: str
    input_key: str
    unit: str | None = None
    value_type: StreamValueType = Field(
        default="number",
        exclude_if=lambda value: value == "number",
    )


SHADOW = (
    "A shadow run records every alarm it would raise as muted evidence and "
    "raises none, so nobody is alerted."
)

MAX_RATIONALE_TEXT = 200
MAX_RATIONALE_SUMMARY = 140


class MonitorRationale(PipelineModel):
    """Why a monitor runs: one line a member reads first, then four short fields."""

    # Left out while unset, so rationales written before it read and store the same.
    summary: str | None = Field(
        default=None,
        max_length=MAX_RATIONALE_SUMMARY,
        exclude_if=lambda value: value is None,
        description="One plain line, read first: what it catches and why.",
    )
    watches: str = Field(
        min_length=1,
        max_length=MAX_RATIONALE_TEXT,
        description="What it looks for, in the device's own terms.",
    )
    why: str = Field(
        min_length=1,
        max_length=MAX_RATIONALE_TEXT,
        description="The main choices of the design and what they trade off.",
    )
    evidence: str = Field(
        min_length=1,
        max_length=MAX_RATIONALE_TEXT,
        description="What the test or shadow period showed, with numbers.",
    )
    limits: str = Field(
        min_length=1,
        max_length=MAX_RATIONALE_TEXT,
        description="What it cannot catch, or where it may be noisy.",
    )

    @field_validator("watches", "why", "evidence", "limits")
    @classmethod
    def written(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Write one or two sentences")
        return " ".join(value.split())

    @field_validator("summary")
    @classmethod
    def one_line(cls, value: str | None) -> str | None:
        return " ".join(value.split()) or None if value is not None else None


MonitorEvent = Literal["started", "stopped"]


class MonitorRecord(PipelineModel):
    """One step in a monitor's history: who started or stopped it, and why."""

    event: MonitorEvent
    author: str = Field(description="The agent's name, or the member's email.")
    author_kind: Literal["agent", "member"]
    rationale: MonitorRationale | None = None
    note: str | None = Field(
        default=None, description="Why it was stopped, where the author said."
    )
    test_run_id: str | None = Field(
        default=None, description="The replay or run that supported the start."
    )
    shadow: bool = False
    at: datetime


class MonitorOrigin(PipelineModel):
    """Who started a monitor and why, with every later step of its history."""

    author: str = Field(description="The agent's name, or the member's email.")
    author_kind: Literal["agent", "member"]
    rationale: MonitorRationale | None = None
    test_run_id: str | None = None
    history: list[MonitorRecord] = Field(
        default_factory=list, description="Every record, the oldest first."
    )


class MonitorSummary(BaseModel):
    """A monitor as the API shows it; workload details stay inside."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    id: str
    display_name: str | None = None
    monitoring_strategy: str | None = None
    model_type: str | None = None
    stream_ids: list[str] = Field(
        default_factory=list,
        description="Catalogue readings the monitor watches.",
        **public("reading_ids", "stream_ids"),
    )
    status: bool = Field(
        description="True while the monitor should run; false once stopped.",
        **public("active", "status"),
    )
    operational_status: dict[str, Any] = Field(default_factory=dict)
    shadow: bool = Field(default=False, description=SHADOW)
    created_at: datetime | None = None
    origin: MonitorOrigin | None = Field(
        default=None,
        description=(
            "Who started the monitor and why. Monitors started before this "
            "was recorded have none."
        ),
    )
    alarms_24h: int = Field(
        default=0, ge=0, description="Alarms the monitor raised in the last 24 hours."
    )
    last_alarm_at: datetime | None = Field(
        default=None,
        description="When the monitor last raised an alarm; null when it raised "
        "none in the last 30 days.",
    )

    @field_validator("stream_ids", mode="before")
    @classmethod
    def no_readings(cls, value: Any) -> Any:
        return [] if value is None else value


class EndedMonitor(MonitorSummary):
    """A monitor that was stopped or deleted, with what it left behind."""

    ended_at: datetime | None = Field(
        default=None, description="When the monitor's last run ended."
    )


class EndedMonitorData(BaseModel):
    """What erasing an ended monitor removes, or removed."""

    alarms: int = Field(ge=0, description="Alarms it raised.")
    results: int = Field(ge=0, description="Scores and other results it saved.")
    runs: int = Field(ge=1, description="Its last run and every run that run replaced.")


class MonitorDetail(MonitorSummary):
    """One monitor with the configuration it was started with."""

    configuration: dict[str, Any] = Field(default_factory=dict)


class PipelineWorkspace(PipelineModel):
    services: list[MonitorSummary] = Field(**public("monitors", "services"))
    selected_service_id: str | None = Field(
        default=None, **public("selected_monitor_id", "selected_service_id")
    )
