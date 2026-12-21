"""Bound pipelines equivalent to monitors configured with the setup forms."""

from off_key_core.models.pipelines import (
    compile_pipeline,
    execution_fingerprint,
    form_inputs,
    lower_form_monitor,
)
from off_key_core.schemas.collection_policy import DEFAULT_INGEST_MAX_PAST_SECONDS
from off_key_core.schemas.pipelines import BoundInput, PipelineExecutionConfig
from off_key_core.schemas.radar import FormMonitorConfig, RadarStartConfig
from off_key_core.schemas.radar_launch import (
    ComponentGraphExecutionConfig,
    MonitorLaunch,
)
from off_key_core.utils.mqtt_topics import derive_monitoring_sensor_keys


def form_pipeline(
    monitoring=None,
    topics=("telemetry/entity/a",),
    *,
    performance_config=None,
    revision_id="revision",
    run_id="run",
) -> PipelineExecutionConfig:
    """The bound execution TACTIC would start for this form configuration."""
    form = {"service_name": "form-monitor", "topics": list(topics)}
    if monitoring is not None:
        form["monitoring"] = (
            monitoring.model_dump(mode="json")
            if hasattr(monitoring, "model_dump")
            else monitoring
        )
    if performance_config is not None:
        form["performance_config"] = (
            performance_config.model_dump(mode="json")
            if hasattr(performance_config, "model_dump")
            else performance_config
        )
    parsed = FormMonitorConfig.model_validate(form)
    definition = compile_pipeline(lower_form_monitor(parsed)).definition
    bindings = [
        BoundInput(
            slot_id=f"input_{index + 1}",
            reading_id=topic,
            entity_id=topic.split("/")[1] if "/" in topic else "entity",
            accepted_topic=topic,
            input_key=key,
        )
        for index, (key, topic) in enumerate(form_inputs(parsed))
    ]
    return PipelineExecutionConfig(
        definition=definition,
        bindings=bindings,
        fingerprint=execution_fingerprint(definition, bindings),
        revision_id=revision_id,
        run_id=run_id,
    )


def minimal_component_graph(
    topics=("telemetry/entity/a",),
    *,
    sensor_key_strategy: str = "leaf",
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
    """The pipeline launch that replaces a setup-form launch with these fields."""
    form = FormMonitorConfig.model_validate(fields)
    return RadarStartConfig(
        **form.model_dump(exclude={"monitoring"}),
        runtime_image=runtime_image,
        pipeline=form_pipeline(
            form.monitoring,
            form.topics,
            performance_config=form.performance_config,
        ),
    )


def stored_revision(launch: RadarStartConfig) -> list:
    """Design rows that own the revision a test launch runs."""
    from off_key_core.db.pipelines import MonitoringPipeline, PipelineRevision

    definition = launch.pipeline.definition.model_dump(mode="json")
    return [
        MonitoringPipeline(
            id="form-design", name="Form monitor", draft=definition, is_template=False
        ),
        PipelineRevision(
            id=launch.pipeline.revision_id,
            pipeline_id="form-design",
            number=1,
            definition=definition,
            fingerprint=launch.pipeline.fingerprint,
            catalog_id="fixture",
        ),
    ]


def stored_run(launch: RadarStartConfig, service_id: str):
    """The run a monitor started with this launch keeps; needs stored_revision."""
    from off_key_core.db.pipelines import PipelineRun

    return PipelineRun(
        id=f"run-{service_id}",
        service_id=service_id,
        revision_id=launch.pipeline.revision_id,
        execution=launch.pipeline.model_dump(mode="json"),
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
            topics or ["telemetry/charger-sim-1/sine"]
        ),
        **({"log_max_lateness_seconds": DEFAULT_INGEST_MAX_PAST_SECONDS} | fields),
    )
