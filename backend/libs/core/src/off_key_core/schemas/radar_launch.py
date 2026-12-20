"""What a RADAR pool child runs: one typed launch document per workload.

TACTIC writes a launch into the workload row; the pool hands it to the child on
standard input and the child validates it with the same model. Nothing about a
workload travels as environment strings: the child's environment holds only
what the pool itself was deployed with (database, secrets, service addresses).
"""

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from off_key_core.config.resource_budget import DEFAULT_RADAR_MEMORY_MB

from ..models.pipeline_digest import digest
from .collection_policy import IngestMaxPastSeconds
from .pipelines import BoundInput, PipelineExecutionConfig
from .radar import PerformanceConfig

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _log_level(value: str) -> str:
    if value.upper() not in LOG_LEVELS:
        raise ValueError(f"Log level must be one of: {list(LOG_LEVELS)}")
    return value.upper()


LogLevel = Annotated[str, AfterValidator(_log_level)]
MemoryLimitMb = Annotated[int, Field(ge=128, le=16384)]


class ComponentGraphExecutionConfig(BaseModel):
    """A pinned aberration.graph/1 document and its live reading bindings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    graph: dict[str, Any]
    bindings: list[BoundInput] = Field(min_length=1)
    # Ordered input_key list per graph input id (matches graph["inputs"] lanes).
    input_lanes: dict[str, list[str]] = Field(min_length=1)
    max_stale_ms: int | None = Field(default=None, ge=0, le=86_400_000)
    fuel: int = Field(default=10_000_000, ge=1_000, le=1_000_000_000)
    held_seconds: dict[str, float] = Field(default_factory=dict)
    # Optional overrides for local/test runs; defaults to COMPONENT_HOST / library dir.
    host_command: list[str] | None = None
    library_dir: str | None = None

    @model_validator(mode="after")
    def validate_graph_and_lanes(self) -> "ComponentGraphExecutionConfig":
        if self.graph.get("format") != "aberration.graph/1":
            raise ValueError("Component graph format must be 'aberration.graph/1'")
        bound_keys = {item.input_key for item in self.bindings}
        for input_id, keys in self.input_lanes.items():
            if not keys:
                raise ValueError(f"Graph input {input_id!r} must bind at least one key")
            missing = [key for key in keys if key not in bound_keys]
            if missing:
                raise ValueError(
                    f"Graph input {input_id!r} references unbound keys: {missing}"
                )
        return self

    @property
    def fingerprint(self) -> str:
        return digest(
            self.model_dump(
                mode="json",
                exclude={"host_command", "library_dir"},
            )
        )


class RadarLimits(BaseModel):
    """How a monitor uses memory, the database and its own health reports."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    memory_limit_mb: MemoryLimitMb = DEFAULT_RADAR_MEMORY_MB
    checkpoint_interval: int = Field(default=10000, ge=1, le=100000)
    # Results waiting for the database; a full queue holds the log reader back.
    max_queue_size: int = Field(default=256, gt=0, le=10000)
    db_write_enabled: bool = True
    db_batch_size: int = Field(default=50, ge=1, le=1000)
    db_batch_timeout: float = Field(default=2.0, ge=0.1, le=3600.0)
    health_check_interval: float = Field(default=30.0, ge=0.1, le=3600.0)
    log_level: LogLevel = "INFO"


class MonitorLaunch(BaseModel):
    """One generation of one monitor, as the pool runs it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["monitor"] = "monitor"
    service_id: str = Field(min_length=1, pattern=r"^\S+$")
    # The generation of the monitor row this launch belongs to; the child
    # refuses to start once the row has moved on.
    lifecycle_version: int = Field(ge=1)
    # The collection rules the bound readings had when the launch was made.
    collection_fingerprint: str = ""
    pipeline: PipelineExecutionConfig | None = None
    component_graph: ComponentGraphExecutionConfig | None = None
    performance: PerformanceConfig = Field(default_factory=PerformanceConfig)
    limits: RadarLimits = Field(default_factory=RadarLimits)
    # A shadow run learns and scores as any other and raises no alarm.
    shadow: bool = False
    # Quiet seconds after which a bound reading raises a silence alarm, by input
    # key, from its catalogue entry; other readings learn theirs.
    silence_after_seconds: dict[str, int] = Field(default_factory=dict)
    # How far behind receipt core accepts event times; the log reader looks back
    # this far so it never skips a row core committed.
    log_max_lateness_seconds: IngestMaxPastSeconds
    # The pool runtime this launch is pinned to; None means TACTIC's default.
    runtime_image: str | None = Field(default=None, max_length=512, pattern=r"^\S+$")
    # Catalogue and collection revisions in effect when the monitor was launched.
    catalogue_revision: int | None = Field(default=None, ge=0)
    collection_revision: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def require_one_execution_target(self) -> "MonitorLaunch":
        if (self.pipeline is None) == (self.component_graph is None):
            raise ValueError(
                "MonitorLaunch requires exactly one of 'pipeline' or 'component_graph'"
            )
        return self

    def fingerprint(self) -> str:
        """What defines the monitor's behaviour, not which row or generation."""
        excluded = {
            "service_id",
            "lifecycle_version",
            "catalogue_revision",
            "collection_revision",
        }
        if self.component_graph is None:
            excluded.add("component_graph")
        if self.pipeline is None:
            excluded.add("pipeline")
        return digest(self.model_dump(mode="json", exclude=excluded))


class PreflightLaunch(BaseModel):
    """A one-off job that builds a pipeline in the target image and reports."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["preflight"] = "preflight"
    pipeline: PipelineExecutionConfig
    memory_limit_mb: MemoryLimitMb = DEFAULT_RADAR_MEMORY_MB


__all__ = [
    "LOG_LEVELS",
    "ComponentGraphExecutionConfig",
    "LogLevel",
    "MonitorLaunch",
    "PreflightLaunch",
    "RadarLimits",
]
