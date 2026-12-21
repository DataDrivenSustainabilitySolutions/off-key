"""Shared RADAR request/response schemas used across backend services."""

from datetime import datetime
from typing import Annotated, Any, Literal
from unicodedata import category

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from off_key_core.utils.mqtt_topics import (
    derive_monitoring_sensor_keys,
    normalize_sensor_key_strategy,
    normalize_static_monitoring_topics,
)

from .components import ComponentGraphExecutionConfig
from .pipelines import SHADOW

__all__ = [
    "MonitorTiming",
    "PerformanceConfig",
    "RadarActivityStatus",
    "RadarCoverageStatus",
    "RadarOperationalProgress",
    "RadarOperationalStage",
    "RadarOperationalStatus",
    "RadarRecoveryStatus",
    "RadarServiceLabel",
    "RadarStartConfig",
    "validate_service_name",
]

RadarOperationalStage = Literal[
    "starting",
    "waiting_for_data",
    "collecting_training",
    "collecting_calibration",
    "training",
    "operational",
    "degraded",
    "failed",
    "stopped",
]


class RadarOperationalProgress(BaseModel):
    """Progress toward a bounded RADAR operational stage."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    current: int = Field(default=0, ge=0)
    target: int = Field(gt=0)


class RadarActivityStatus(BaseModel):
    """Current input, scoring and persistence activity, separate from heartbeat age."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    # Seconds after which each input's last value counts as stale, by input.
    stale_after_seconds: dict[str, float] = Field(default_factory=dict)
    last_input_at: datetime | None = None
    last_processed_at: datetime | None = None
    last_inference_at: datetime | None = None
    last_persisted_at: datetime | None = None
    missing_sensors: list[str] = Field(default_factory=list)
    stale_sensors: list[str] = Field(default_factory=list)
    inputs_stalled: bool = False
    inference_stalled: bool = False
    persistence_stalled: bool = False


class RadarCoverageStatus(BaseModel):
    """Known local losses in an MQTT stream without a durable replay cursor."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    delivery: Literal["best_effort"] = "best_effort"
    has_gaps: bool = False
    received_message_count: int = Field(default=0, ge=0)
    dropped_message_count: int = Field(default=0, ge=0)
    dropped_by_reason: dict[str, Annotated[int, Field(ge=0)]] = Field(
        default_factory=dict
    )
    possible_gap_count: int = Field(default=0, ge=0)
    last_gap_at: datetime | None = None
    last_gap_reason: str | None = None

    @model_validator(mode="after")
    def retain_known_gaps(self) -> "RadarCoverageStatus":
        if self.dropped_message_count or self.possible_gap_count:
            object.__setattr__(self, "has_gaps", True)
        return self


class RadarRecoveryStatus(BaseModel):
    """Persisted checkpoint progress and the log position it resumes from."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    storage: Literal["none", "database"] = "none"
    restored: bool = False
    restored_processed_count: int | None = Field(default=None, ge=0)
    restored_saved_at: datetime | None = None
    saved_processed_count: int | None = Field(default=None, ge=0)
    saved_at: datetime | None = None
    # The telemetry log position each checkpoint holds; a restart replays the
    # readings after it, so nothing is lost between checkpoints.
    restored_log_position: int | None = Field(default=None, ge=0)
    saved_log_position: int | None = Field(default=None, ge=0)
    input_recovery: Literal["log_replay"] | None = None
    # Why a saved state was set aside and the monitor learns again.
    relearning_reason: str | None = None


class RadarOperationalStatus(BaseModel):
    """Current runtime stage reported by a RADAR workload."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    stage: RadarOperationalStage = "starting"
    detail: str | None = None
    progress: RadarOperationalProgress | None = None
    message_count: int = Field(default=0, ge=0)
    processed_message_count: int = Field(default=0, ge=0)
    last_alignment_status: str | None = None
    error: str | None = None
    updated_at: datetime | None = None
    # Database receipt time survives replacement of the latest runtime report.
    first_heartbeat_at: datetime | None = None
    is_stale: bool = False
    coverage: RadarCoverageStatus = Field(default_factory=RadarCoverageStatus)
    # Seconds the monitor's reading of the telemetry log trails its newest
    # row; 0 once caught up, None before its first read.
    log_lag_seconds: float | None = Field(default=None, ge=0)
    recovery: RadarRecoveryStatus | None = None
    activity: RadarActivityStatus | None = None
    pipeline_state: dict[str, Any] | None = None


class MonitorTiming(BaseModel):
    """How long each reading's last value stays usable in an observation.

    A monitor learns each reading's usual interval from its own arrivals. The
    reading's last value counts for ``hold_intervals`` of those intervals, and
    never for less than ``minimum_hold_seconds``.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    hold_intervals: float = Field(default=3.0, ge=1.0, le=1000.0, allow_inf_nan=False)
    minimum_hold_seconds: float = Field(
        default=30.0, gt=0.0, le=7 * 86400, allow_inf_nan=False
    )
    future_tolerance_seconds: float = Field(
        default=5.0, ge=0.0, le=300.0, allow_inf_nan=False
    )
    out_of_order_seconds: float = Field(
        default=0.0,
        ge=0.0,
        le=300.0,
        allow_inf_nan=False,
        exclude_if=lambda value: value == 0.0,
    )

    def timing(self) -> "MonitorTiming":
        """These settings alone, also from a configuration that extends them."""
        return MonitorTiming(
            **{name: getattr(self, name) for name in MonitorTiming.model_fields}
        )


class PerformanceConfig(MonitorTiming):
    """Performance options for RADAR workloads.

    ``sensor_key_strategy`` names the detector features after the recorded
    topics; a monitor set up by reading id keeps the default.
    """

    sensor_key_strategy: str = "full_hierarchy"

    @field_validator("sensor_key_strategy")
    @classmethod
    def validate_sensor_key_strategy(cls, value: str) -> str:
        return normalize_sensor_key_strategy(value)


def validate_service_name(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 120 or any(category(char) == "Cc" for char in value):
        raise ValueError(
            "Use a service name of 1 to 120 characters without control characters"
        )
    return value


class RadarServiceLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=120, strict=True)

    _name = field_validator("display_name")(validate_service_name)


class RadarStartConfig(BaseModel):
    """One validated component-graph monitor launch, from start to orchestration."""

    model_config = ConfigDict(extra="forbid")

    service_name: str = Field(min_length=1)
    display_name: str | None = Field(
        default=None, min_length=1, max_length=120, strict=True
    )
    topics: list[str]
    performance_config: PerformanceConfig = Field(default_factory=PerformanceConfig)
    launch_version: Literal[2] = 2
    component_graph: ComponentGraphExecutionConfig
    # A property of the start, not of what is executed: a shadow run and a live
    # one of the same graph learn the same state.
    shadow: bool = Field(default=False, description=SHADOW)
    # The RADAR pool runtime the run is pinned to: only a pool replica running
    # it claims the run's workload.
    runtime_image: str | None = Field(default=None, max_length=512, pattern=r"^\S+$")
    # Quiet seconds after which a bound reading raises a silence alarm, by input
    # key: copied at activation from readings whose catalogue entry sets one.
    silence_after_seconds: dict[str, int] = Field(default_factory=dict)
    # Catalogue and collection revisions snapshotted at activation.
    catalogue_revision: int | None = Field(default=None, ge=0)
    collection_revision: int | None = Field(default=None, ge=0)

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str | None) -> str | None:
        return validate_service_name(value) if value is not None else None

    @field_validator("topics")
    @classmethod
    def validate_topics(cls, value: list[str]) -> list[str]:
        return normalize_static_monitoring_topics(value)

    @field_validator("performance_config", mode="before")
    @classmethod
    def normalize_optional_options(cls, value: Any) -> Any:
        return {} if value is None else value

    def sensor_keys(self) -> list[str]:
        return derive_monitoring_sensor_keys(
            self.topics,
            sensor_key_strategy=self.performance_config.sensor_key_strategy,
        )

    @property
    def bindings(self):
        return self.component_graph.bindings

    @model_validator(mode="after")
    def validate_bindings(self) -> "RadarStartConfig":
        bindings = self.component_graph.bindings
        if set(self.topics) != {binding.accepted_topic for binding in bindings}:
            raise ValueError(
                "Component graph bindings must exactly match subscription topics"
            )
        keys_by_topic = dict(zip(self.topics, self.sensor_keys(), strict=True))
        if any(
            binding.input_key != keys_by_topic[binding.accepted_topic]
            for binding in bindings
        ):
            raise ValueError("Bound input keys must match the alignment feature schema")
        if not set(self.silence_after_seconds) <= {
            binding.input_key for binding in bindings
        }:
            raise ValueError("Silence limits must name bound input keys")
        return self
