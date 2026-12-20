"""
Configuration for the RADAR monitor runtime
"""

from typing import TextIO

from off_key_core.config.resource_budget import DEFAULT_RADAR_MEMORY_MB
from off_key_core.models.pipelines import derive_monitoring_config
from off_key_core.schemas.collection_policy import (
    DEFAULT_INGEST_MAX_PAST_SECONDS,
    IngestMaxPastSeconds,
)
from off_key_core.schemas.pipelines import BoundInput, PipelineExecutionConfig
from off_key_core.schemas.radar import (
    MonitoringConfig,
    PerformanceConfig,
)
from off_key_core.schemas.radar_launch import (
    ComponentGraphExecutionConfig,
    MonitorLaunch,
)
from off_key_core.utils.mqtt_topics import normalize_static_monitoring_topics
from pydantic import ConfigDict, Field, field_validator, model_validator

# Pipeline workers report at least this often; TACTIC's activation heartbeat
# window must stay above it.
PIPELINE_HEARTBEAT_INTERVAL_CAP = 5.0


class AnomalyDetectionConfig(PerformanceConfig):
    """Configuration for anomaly detection models"""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    # Derived from the pipeline for legacy runs; None for component graphs.
    monitoring: MonitoringConfig | None = None
    pipeline: PipelineExecutionConfig | None = None
    component_graph: ComponentGraphExecutionConfig | None = None
    # A shadow run learns and scores as any other and raises no alarm.
    shadow: bool = False
    subscription_topics: list[str] = Field(default_factory=list)
    memory_limit_mb: int = Field(default=DEFAULT_RADAR_MEMORY_MB, ge=128, le=16384)
    checkpoint_interval: int = 10000

    @property
    def bindings(self) -> list[BoundInput]:
        if self.component_graph is not None:
            return self.component_graph.bindings
        assert self.pipeline is not None
        return self.pipeline.bindings

    @property
    def held_seconds(self) -> dict[str, float]:
        if self.component_graph is not None:
            return self.component_graph.held_seconds
        assert self.pipeline is not None
        return self.pipeline.held_seconds

    @property
    def model_label(self) -> str:
        if self.component_graph is not None:
            return "component_graph"
        assert self.monitoring is not None
        return self.monitoring.model_type

    @property
    def strategy_label(self) -> str:
        if self.component_graph is not None:
            return "component_graph"
        assert self.monitoring is not None
        return self.monitoring.strategy

    @model_validator(mode="after")
    def validate_pipeline_resources(self):
        if (self.pipeline is None) == (self.component_graph is None):
            raise ValueError(
                "AnomalyDetectionConfig requires exactly one of "
                "'pipeline' or 'component_graph'"
            )
        if self.pipeline is not None:
            from ..pipelines.plan import ExecutionPlan
            from ..pipelines.resources import estimate_resources

            estimate_resources(ExecutionPlan(self.pipeline), self.memory_limit_mb)
        return self

    @model_validator(mode="before")
    @classmethod
    def normalize_pipeline_monitoring(cls, value):
        if not isinstance(value, dict):
            return value
        if value.get("component_graph") is not None:
            result = dict(value)
            graph_cfg = ComponentGraphExecutionConfig.model_validate(
                result["component_graph"]
            )
            expected_topics = sorted(item.accepted_topic for item in graph_cfg.bindings)
            supplied_topics = result.get("subscription_topics")
            if (
                supplied_topics is not None
                and sorted(supplied_topics) != expected_topics
            ):
                raise ValueError(
                    "Subscription topics conflict with component graph bindings"
                )
            result["subscription_topics"] = expected_topics
            if "health_check_interval" in cls.model_fields:
                result["health_check_interval"] = min(
                    result.get(
                        "health_check_interval", PIPELINE_HEARTBEAT_INTERVAL_CAP
                    ),
                    PIPELINE_HEARTBEAT_INTERVAL_CAP,
                )
            return result
        if value.get("pipeline") is None:
            return value
        result = dict(value)
        pipeline = PipelineExecutionConfig.model_validate(result["pipeline"])
        derived = derive_monitoring_config(pipeline.definition)
        supplied = result.get("monitoring")
        if supplied is not None:
            supplied = (
                supplied.model_dump(mode="json")
                if hasattr(supplied, "model_dump")
                else supplied
            )
            if supplied != derived.model_dump(mode="json"):
                raise ValueError("Monitoring configuration conflicts with pipeline")
        result["monitoring"] = derived
        expected_topics = sorted(item.accepted_topic for item in pipeline.bindings)
        supplied_topics = result.get("subscription_topics")
        if supplied_topics is not None and sorted(supplied_topics) != expected_topics:
            raise ValueError("Subscription topics conflict with pipeline bindings")
        result["subscription_topics"] = expected_topics
        # Bound graph inspection uses the existing ownership-fenced heartbeat.
        # A single publication serves workspace summaries and selected previews.
        if "health_check_interval" in cls.model_fields:
            result["health_check_interval"] = min(
                result.get("health_check_interval", PIPELINE_HEARTBEAT_INTERVAL_CAP),
                PIPELINE_HEARTBEAT_INTERVAL_CAP,
            )
        return result


class RadarConfig(AnomalyDetectionConfig):
    """One monitor's runtime configuration."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    service_id: str = Field(default="default", min_length=1)
    # The monitor row's generation; None for a run outside the pool.
    lifecycle_version: int | None = Field(default=None, ge=1)

    # The accepted telemetry topics of the pipeline's bindings; each names one
    # stored stream the monitor reads from the telemetry log.
    subscription_topics: list[str] = Field(
        default_factory=lambda: ["telemetry/charger-sim-1/sine"]
    )
    # Database settings
    db_write_enabled: bool = True
    db_batch_size: int = Field(default=50, gt=0)
    db_batch_timeout: float = Field(default=2.0, gt=0)
    # Results waiting for the database; a full queue holds the log reader back.
    max_queue_size: int = Field(default=256, gt=0, le=10000)

    # Telemetry log reads
    log_poll_seconds: float = Field(default=0.5, gt=0, le=30)
    log_batch_size: int = Field(default=500, gt=0, le=10000)
    # Set from the launch, which carries core's intake bound.
    log_max_lateness_seconds: IngestMaxPastSeconds = DEFAULT_INGEST_MAX_PAST_SECONDS

    # Monitoring
    health_check_interval: float = 30.0
    log_level: str = "INFO"
    # Quiet seconds after which a reading raises a silence alarm, by input key,
    # from its catalogue entry; other readings learn theirs.
    silence_after_seconds: dict[str, float] = Field(default_factory=dict)

    # Input validation
    max_feature_count: int = 100
    max_string_length: int = 1000

    @field_validator("subscription_topics")
    @classmethod
    def validate_subscription_topics(cls, value: list[str]) -> list[str]:
        """Keep the runtime feature schema concrete and single-charger."""
        return normalize_static_monitoring_topics(value)


def radar_config(launch: MonitorLaunch) -> RadarConfig:
    """The runtime configuration of one monitor launch."""
    return RadarConfig(
        service_id=launch.service_id,
        lifecycle_version=launch.lifecycle_version,
        pipeline=launch.pipeline,
        component_graph=launch.component_graph,
        shadow=launch.shadow,
        silence_after_seconds=launch.silence_after_seconds,
        log_max_lateness_seconds=launch.log_max_lateness_seconds,
        **launch.performance.model_dump(),
        **launch.limits.model_dump(),
    )


_current: RadarConfig | None = None


def read_radar_launch(stream: TextIO) -> RadarConfig:
    """Read this process's launch, once, from the stream the pool wrote it to."""
    global _current
    _current = radar_config(MonitorLaunch.model_validate_json(stream.read()))
    return _current


def use_radar_config(config: RadarConfig | None) -> None:
    """Set the configuration this process runs; tests run several in turn."""
    global _current
    _current = config


def get_radar_config() -> RadarConfig:
    """The configuration of the monitor this process runs."""
    if _current is None:
        raise RuntimeError("This process has not read a monitor launch")
    return _current
