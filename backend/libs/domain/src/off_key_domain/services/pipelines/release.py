"""Explicit saved-configuration normalization and linked release runs."""

from copy import deepcopy

from off_key_core.db.models import MonitoringService, PipelineRun
from off_key_core.models import ABERRANT_VERSION
from off_key_core.models.pipelines import (
    compile_pipeline,
    derive_monitoring_config,
    execution_fingerprint,
)
from off_key_core.schemas.pipelines import PipelineExecutionConfig
from off_key_core.schemas.radar import RadarOperationalStatus, RadarStartConfig
from sqlalchemy import select

from ..orchestration.monitor_intent import next_lifecycle_version
from ..orchestration.radar_launch import build_monitor_launch
from .preflight import PipelinePreflight

# Aberrant versions whose saved launches this release restarts. A release that
# changes the pin adds the version it replaces once its settings are reviewed.
REVIEWED_ABERRANT_VERSIONS = frozenset({ABERRANT_VERSION})


def _reviewed_saved_launch(value: dict) -> dict:
    """A copy whose adaptive model version this release can run."""
    value = deepcopy(value)
    monitoring = value.get("monitoring", {})
    if monitoring.get("strategy") == "adaptive_stream":
        previous = monitoring.get("aberrant_version", ABERRANT_VERSION)
        if previous not in REVIEWED_ABERRANT_VERSIONS:
            raise ValueError(
                f"No reviewed release normalization for Aberrant {previous}"
            )
        monitoring["aberrant_version"] = ABERRANT_VERSION
    return value


def normalize_saved_launch(value: dict) -> RadarStartConfig:
    """A saved launch compiled by this release, for the image it resolves."""
    if value.get("component_graph"):
        copied = deepcopy(value)
        copied["runtime_image"] = None
        return RadarStartConfig.model_validate(copied)
    if not value.get("pipeline"):
        raise ValueError("An active monitor's saved launch has no pipeline")
    value = _reviewed_saved_launch(value)
    execution = PipelineExecutionConfig.model_validate(value["pipeline"])
    definition = compile_pipeline(execution.definition).definition
    execution = execution.model_copy(
        update={
            "definition": definition,
            "fingerprint": execution_fingerprint(definition, execution.bindings),
        }
    )
    value["pipeline"] = execution.model_dump(mode="json")
    value["monitoring"] = derive_monitoring_config(definition).model_dump(mode="json")
    # The target release image must be resolved again, never the predecessor image.
    value["runtime_image"] = None
    return RadarStartConfig.model_validate(value)


async def prepare_release_monitors(session, operation, workloads):
    """Pin each restarting monitor to the target image and preflight it there."""
    snapshots = list(operation.monitors)
    preflight = PipelinePreflight(workloads)
    for index, monitor in enumerate(snapshots):
        if monitor["config"] is None or monitor.get("preflight"):
            continue
        config = RadarStartConfig.model_validate(monitor["config"])
        image = config.runtime_image
        if image is None:
            image = await preflight.resolve_image()
            config = config.model_copy(update={"runtime_image": image})
            monitor = monitor | {"config": config.model_dump(mode="json")}
            snapshots[index] = monitor
            operation.monitors = list(snapshots)
            await session.commit()
        if config.pipeline is None:
            snapshots[index] = monitor | {
                "preflight": {"status": "skipped_component_graph"}
            }
            operation.monitors = list(snapshots)
            await session.commit()
            continue
        report = await preflight.run(
            f"release-{config.pipeline.run_id}", config.pipeline, image
        )
        snapshots[index] = monitor | {"preflight": report}
        operation.monitors = list(snapshots)
        await session.commit()


async def relaunch_release_monitor(session, service_id: str, config) -> None:
    """Point a monitor whose worker stopped at its release launch.

    The monitor keeps its id, run and checkpoint, so its worker resumes what it
    learned unless its configuration or model runtime changed. The caller commits
    this together with the release's record that the monitor stopped.
    """
    service = await session.get(
        MonitoringService, service_id, with_for_update=True, populate_existing=True
    )
    if service is None or service.desired_state != "running":
        raise ValueError("A restarting monitor no longer requests to run")
    version = next_lifecycle_version(service)
    launch = build_monitor_launch(
        service_id=service.id,
        lifecycle_version=version,
        collection_fingerprint=service.collection_fingerprint or "",
        config=config,
        validate_params=True,
    )
    status = RadarOperationalStatus(
        stage="starting", detail="Restarting after a release."
    )
    service.workload_id = None
    service.lifecycle_version = version
    service.launch_config = config.model_dump(mode="json")
    service.config_fingerprint = launch.fingerprint()
    service.operational_stage = status.stage
    service.operational_status = status.model_dump(mode="json", exclude_none=True)
    # Only a heartbeat of the restarted worker shows it is healthy.
    service.operational_updated_at = None
    run = await session.scalar(
        select(PipelineRun).where(PipelineRun.service_id == service.id)
    )
    if run is not None:
        run.execution = config.pipeline.model_dump(mode="json")
        run.launch_config = config.model_dump(mode="json")
