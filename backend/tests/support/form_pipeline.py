"""Component-graph launch fixtures for RADAR and TACTIC tests."""

from off_key_core.schemas.collection_policy import DEFAULT_INGEST_MAX_PAST_SECONDS
from off_key_core.schemas.pipelines import BoundInput
from off_key_core.schemas.radar import PerformanceConfig, RadarStartConfig
from off_key_core.schemas.radar_launch import (
    ComponentGraphExecutionConfig,
    MonitorLaunch,
)
from off_key_core.utils.mqtt_topics import derive_monitoring_sensor_keys


def minimal_component_graph(
    topics=("telemetry/entity/a",),
    *,
    sensor_key_strategy: str = "full_hierarchy",
) -> ComponentGraphExecutionConfig:
    """A minimal valid component-graph execution config bound to these topics."""
    topic_list = list(topics)
    keys = derive_monitoring_sensor_keys(
        topic_list, sensor_key_strategy=sensor_key_strategy
    )
    bindings = [
        BoundInput(
            slot_id=f"input_{index + 1}",
            reading_id=topic,
            entity_id=topic.split("/")[1] if "/" in topic else "entity",
            accepted_topic=topic,
            input_key=key,
        )
        for index, (topic, key) in enumerate(zip(topic_list, keys, strict=True))
    ]
    graph = {
        "format": "aberration.graph/1",
        "title": "Test graph",
        "inputs": [
            {
                "id": "x",
                "reading": {
                    "source": "test",
                    "entity": bindings[0].entity_id,
                    "field": bindings[0].input_key,
                },
            }
        ],
        "nodes": [
            {
                "id": "rule",
                "component": "zscore-rule@0.1.0",
                "digest": "sha256:" + "0" * 64,
                "settings": {"size": 5, "threshold": 3.0, "direction": "both"},
            }
        ],
        "wires": [{"from": "x", "to": "rule.x"}],
    }
    return ComponentGraphExecutionConfig(
        graph=graph,
        bindings=bindings,
        input_lanes={"x": [binding.input_key for binding in bindings]},
    )


def form_radar_config(
    monitoring=None, topics=("telemetry/entity/a",), config_class=None, **fields
):
    """A RADAR configuration running a minimal component graph on these topics."""
    del monitoring
    if config_class is None:
        from off_key_radar.config.config import AnomalyDetectionConfig

        config_class = AnomalyDetectionConfig
    strategy = fields.get("sensor_key_strategy", "leaf")
    return config_class(
        component_graph=minimal_component_graph(topics, sensor_key_strategy=strategy),
        **fields,
    )


def form_launch(*, runtime_image=None, **fields) -> RadarStartConfig:
    """A component-graph RadarStartConfig fixture for orchestration tests."""
    fields.pop("monitoring", None)
    topics = list(fields.pop("topics", ["telemetry/entity/a"]))
    perf_raw = fields.pop("performance_config", None)
    perf = (
        PerformanceConfig.model_validate(perf_raw)
        if perf_raw is not None
        else PerformanceConfig()
    )
    return RadarStartConfig(
        **fields,
        topics=topics,
        performance_config=perf,
        runtime_image=runtime_image,
        component_graph=minimal_component_graph(
            topics, sensor_key_strategy=perf.sensor_key_strategy
        ),
    )


def stored_revision(launch: RadarStartConfig) -> list:
    """Design rows that own a synthetic revision for release/ended-monitor tests."""
    from off_key_core.db.pipelines import MonitoringPipeline, PipelineRevision

    graph = launch.component_graph.graph
    return [
        MonitoringPipeline(
            id="form-design", name="Form monitor", draft=graph, is_template=False
        ),
        PipelineRevision(
            id="revision",
            pipeline_id="form-design",
            number=1,
            definition=graph,
            fingerprint=launch.component_graph.fingerprint(),
            catalog_id="fixture",
        ),
    ]


def stored_run(launch: RadarStartConfig, service_id: str):
    """The run a monitor started with this launch keeps; needs stored_revision."""
    from off_key_core.db.pipelines import PipelineRun

    return PipelineRun(
        id=f"run-{service_id}",
        service_id=service_id,
        revision_id="revision",
        execution=launch.component_graph.model_dump(mode="json"),
        launch_config=launch.model_dump(mode="json"),
        layout={},
        status="running",
    )


def form_monitor_launch(
    monitoring=None, topics=None, *, service_id="monitor", **fields
) -> MonitorLaunch:
    """The launch the pool would hand a monitor running a component graph."""
    del monitoring
    return MonitorLaunch(
        service_id=service_id,
        lifecycle_version=1,
        component_graph=minimal_component_graph(
            topics or ["telemetry/charger-sim-1/sine"], sensor_key_strategy="leaf"
        ),
        **({"log_max_lateness_seconds": DEFAULT_INGEST_MAX_PAST_SECONDS} | fields),
    )
