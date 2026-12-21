"""Explicit saved-configuration normalization and linked release runs."""

from copy import deepcopy

from off_key_core.db.models import MonitoringService, PipelineRun
from off_key_core.schemas.radar import RadarOperationalStatus, RadarStartConfig
from sqlalchemy import select

from ...config.config import get_tactic_settings
from ..orchestration.monitor_intent import next_lifecycle_version
from ..orchestration.radar_launch import build_monitor_launch


def normalize_saved_launch(value: dict) -> RadarStartConfig:
    """A saved launch normalized for the target release image."""
    if not value.get("component_graph"):
        raise ValueError("An active monitor's saved launch has no component_graph")
    copied = deepcopy(value)
    # The target release image must be resolved again, never the predecessor image.
    copied["runtime_image"] = None
    return RadarStartConfig.model_validate(copied)


async def prepare_release_monitors(session, operation, workloads):
    """Pin each restarting monitor to the target release image."""
    del workloads
    snapshots = list(operation.monitors)
    target_image = get_tactic_settings().config.radar_image
    for index, monitor in enumerate(snapshots):
        if monitor["config"] is None or monitor.get("preflight"):
            continue
        config = RadarStartConfig.model_validate(monitor["config"])
        if config.runtime_image is None:
            config = config.model_copy(update={"runtime_image": target_image})
            monitor = monitor | {"config": config.model_dump(mode="json")}
            snapshots[index] = monitor
            operation.monitors = list(snapshots)
            await session.commit()
        snapshots[index] = monitor | {
            "preflight": {"status": "skipped_component_graph"}
        }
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
        run.execution = config.component_graph.model_dump(mode="json")
        run.launch_config = config.model_dump(mode="json")
