"""Private CLI for resumable release maintenance; run through trusted SSH only."""

import argparse
import asyncio
import json
import re
from datetime import UTC, datetime

from off_key_core.db.base import get_async_session_local
from off_key_core.db.collection import lock_collection_configuration
from off_key_core.db.models import DeploymentMaintenance, MonitoringService, PipelineRun
from off_key_core.db.pipeline_claims import (
    monitor_claim_condition,
    require_no_pipeline_activation,
)
from off_key_core.db.pipeline_locks import complete_stopped_runs, lock_execution_records
from off_key_core.schemas.radar import RadarStartConfig
from off_key_domain.services.orchestration.monitor_intent import complete_stop
from off_key_domain.services.orchestration.radar import RadarOrchestrationService
from off_key_domain.services.orchestration.radar_lifecycle import (
    RadarLifecycleController,
)
from off_key_domain.services.orchestration.radar_status import (
    RUNTIME_STATUS_STALE_AFTER_SECONDS,
    heartbeat_age_seconds,
)
from off_key_domain.services.pipelines.release import (
    normalize_saved_launch,
    prepare_release_monitors,
    relaunch_release_monitor,
)
from sqlalchemy import select, text

# A saved launch can be restarted without reading the old workload.
_LAUNCH_KEYS = ("service_name", "topics", "monitoring")
RELEASE_ABORTED_DETAIL = (
    "A release stopped before this monitor restarted. Start it again."
)


def _has_launch(configuration: dict) -> bool:
    if not all(key in configuration for key in ("service_name", "topics")):
        return False
    return bool(configuration.get("component_graph")) or bool(
        configuration.get("monitoring")
    )


async def prepare_operation(session, workloads, revision: str):
    await lock_collection_configuration(session)
    await require_no_pipeline_activation(session)
    operation = await session.get(DeploymentMaintenance, 1)
    if operation is not None and operation.phase != "complete":
        if operation.revision != revision:
            raise ValueError("A different release requires recovery before deploying")
        if operation.phase != "quiescing":
            await session.commit()
            return operation
    snapshots = []
    services = await session.scalars(
        select(MonitoringService).where(monitor_claim_condition())
    )
    for service in services:
        restart = service.stop_requested_at is None
        if restart and not _has_launch(service.launch_config or {}):
            raise ValueError("An active monitor has no saved launch configuration")
        snapshot = {
            "service_id": service.id,
            "workload_id": service.workload_id,
            "stopped": False,
            "restarted": False,
            "config": None,
        }
        if restart:
            snapshot["config"] = normalize_saved_launch(
                service.launch_config
            ).model_dump(mode="json")
        snapshots.append(snapshot)
    if operation is None:
        operation = DeploymentMaintenance(id=1)
        session.add(operation)
    operation.revision = revision
    operation.phase = "preparing"
    operation.monitors = snapshots
    operation.updated_at = datetime.now(UTC)
    await session.commit()
    return operation


async def reserve(session, revision: str) -> dict:
    """Gate mutations before deployment quiesces writers or applies migrations."""
    await lock_collection_configuration(session)
    if (
        await session.scalar(text("SELECT to_regclass('deployment_maintenance')"))
        is None
    ):
        # A fresh, empty database has no application intent or writers to
        # arbitrate. The infrastructure installs the schema before begin
        # creates its gate.
        await session.commit()
        return {"phase": "uninitialized"}
    await require_no_pipeline_activation(session)
    operation = await session.get(DeploymentMaintenance, 1)
    if operation is not None and operation.phase != "complete":
        if operation.revision != revision:
            raise ValueError("A different release requires recovery before deploying")
        await session.commit()
        return {"phase": operation.phase}
    if operation is None:
        operation = DeploymentMaintenance(
            id=1,
            revision=revision,
            phase="quiescing",
            monitors=[],
            updated_at=datetime.now(UTC),
        )
        session.add(operation)
    services = await session.scalars(
        select(MonitoringService).where(monitor_claim_condition())
    )
    operation.monitors = [
        {
            "service_id": service.id,
            "workload_id": service.workload_id,
            "config": service.launch_config,
            "active": service.stop_requested_at is None,
            "stopped": False,
            "restarted": False,
        }
        for service in services
    ]
    operation.revision = revision
    operation.phase = "quiescing"
    operation.updated_at = datetime.now(UTC)
    await session.commit()
    return {"phase": operation.phase}


async def begin(session, orchestration, revision: str) -> dict:
    operation = await prepare_operation(session, orchestration.workloads, revision)
    if operation.phase != "preparing":
        return {"phase": operation.phase, "monitors": len(operation.monitors)}
    await prepare_release_monitors(session, operation, orchestration.workloads)
    snapshots = list(operation.monitors)
    for index, monitor in enumerate(snapshots):
        if not monitor["stopped"]:
            await stop_release_monitor(session, orchestration, monitor, revision)
            snapshots[index] = monitor | {"stopped": True}
            operation.monitors = list(snapshots)
            operation.updated_at = datetime.now(UTC)
            await session.commit()
    operation.phase = "stopped"
    operation.updated_at = datetime.now(UTC)
    await session.commit()
    return {"phase": operation.phase, "monitors": len(operation.monitors)}


async def stop_release_monitor(session, orchestration, monitor, revision):
    """Stop a monitor's worker and point the monitor at its release launch.

    A monitor that restarts keeps its id, run and checkpoint; one whose stop was
    pending is retired. On uncertainty the claim stays and the release blocks.
    """
    service_id = monitor["service_id"]
    if monitor["config"] is None:
        service = await session.get(MonitoringService, service_id)
        if service is not None and not await orchestration.stop_radar_service(
            service.id, deployment_revision=revision
        ):
            raise ValueError(
                "A retiring monitor could not stop; deployment remains blocked"
            )
        return
    # The worker saves its checkpoint as it stops.
    await orchestration.workloads.remove_intent(service_id, monitor["workload_id"])
    await relaunch_release_monitor(
        session, service_id, RadarStartConfig.model_validate(monitor["config"])
    )


async def resume(session, orchestration, revision: str) -> dict:
    await lock_collection_configuration(session)
    operation = await session.get(DeploymentMaintenance, 1)
    if operation is None or operation.revision != revision:
        raise ValueError("No matching deployment maintenance operation")
    if operation.phase not in {"stopped", "restarted"}:
        raise ValueError("Monitor stops must complete before restarting")
    snapshots = list(operation.monitors)
    await session.commit()
    lifecycle = RadarLifecycleController(session, orchestration.workloads)
    for index, monitor in enumerate(snapshots):
        if monitor["config"] is None or monitor["restarted"]:
            continue
        await lifecycle.complete_creation(monitor["service_id"])
        snapshots[index] = monitor | {"restarted": True}
        operation.monitors = list(snapshots)
        operation.updated_at = datetime.now(UTC)
        await session.commit()
    operation.phase = "restarted"
    await session.commit()
    return {
        "phase": operation.phase,
        "restarted": sum(monitor["restarted"] for monitor in snapshots),
    }


async def verify_restarted(session, revision: str, *, lock: bool = False) -> dict:
    operation = await session.get(DeploymentMaintenance, 1)
    if operation is None or operation.revision != revision:
        raise ValueError("No matching deployment maintenance operation")
    if operation.phase not in {"restarted", "complete"}:
        raise ValueError("Monitors have not been restarted")
    for monitor in operation.monitors:
        if monitor["config"] is None:
            continue
        await verify_monitor(session, monitor["service_id"], lock=lock)
    return {"verified": len(operation.monitors)}


_QUIET_INPUT_DETAILS = frozenset(
    {"Monitored inputs are stale", "Monitored inputs are missing"}
)


def _degraded_only_by_quiet_inputs(service: MonitoringService) -> bool:
    """True when a monitor is degraded solely because its upstream sensors are quiet."""
    status = getattr(service, "operational_status", None)
    if not isinstance(status, dict) or status.get("error"):
        return False
    coverage = status.get("coverage")
    if isinstance(coverage, dict) and coverage.get("has_gaps"):
        return False
    activity = status.get("activity")
    if not isinstance(activity, dict):
        return False
    if not activity.get("inputs_stalled") or activity.get("persistence_stalled"):
        return False
    return status.get("detail") in _QUIET_INPUT_DETAILS


async def verify_monitor(session, service_id, *, lock: bool = False):
    statement = (
        select(PipelineRun)
        .where(PipelineRun.service_id == service_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        statement = statement.with_for_update()
    run = await session.scalar(statement)
    service = await session.get(
        MonitoringService,
        service_id,
        with_for_update=lock,
        populate_existing=True,
    )
    is_component_graph = bool(
        (getattr(service, "launch_config", None) or {}).get("component_graph")
    )
    unhealthy_stage = service is not None and (
        service.operational_stage in {"failed", "stopped"}
        or (
            service.operational_stage == "degraded"
            and not _degraded_only_by_quiet_inputs(service)
        )
    )
    if (
        service is None
        or (run is None and not is_component_graph)
        or (run is not None and (run.ended_at is not None or run.status == "failed"))
        or not service.active
        or service.operational_updated_at is None
        or heartbeat_age_seconds(service.operational_updated_at)
        > RUNTIME_STATUS_STALE_AFTER_SECONDS
        or unhealthy_stage
    ):
        raise ValueError("A restarted monitor is not reporting healthy runtime status")


async def verify_active(session) -> dict:
    services = (
        await session.scalars(
            select(MonitoringService.id).where(
                monitor_claim_condition(),
                MonitoringService.stop_requested_at.is_(None),
            )
        )
    ).all()
    for service_id in services:
        await verify_monitor(session, service_id)
    return {"verified": len(services)}


async def finish_static(session, revision: str) -> dict:
    """Complete the shared release reservation without stopping any monitor."""
    await lock_collection_configuration(session)
    operation = await session.get(DeploymentMaintenance, 1)
    if (
        operation is None
        or operation.revision != revision
        or operation.phase != "quiescing"
    ):
        raise ValueError("No matching unchanged static release reservation")
    for monitor in operation.monitors:
        if "active" not in monitor or monitor["stopped"] or monitor["restarted"]:
            raise ValueError("A static release cannot complete a monitor cutover")
        if not monitor["active"]:
            continue
        service = await session.get(
            MonitoringService,
            monitor["service_id"],
            with_for_update=True,
            populate_existing=True,
        )
        if service is None:
            raise ValueError(
                "An existing monitor is not reporting healthy runtime status"
            )
        if service.stop_requested_at is not None:
            continue
        await verify_monitor(session, monitor["service_id"], lock=True)
        if service.workload_id != monitor["workload_id"]:
            raise ValueError("A static release replaced an existing monitor worker")
    operation.phase = "complete"
    operation.updated_at = datetime.now(UTC)
    await session.commit()
    return {"phase": "complete"}


async def finish(session, revision: str) -> dict:
    await lock_collection_configuration(session)
    await verify_restarted(session, revision, lock=True)
    operation = await session.get(DeploymentMaintenance, 1)
    operation.phase = "complete"
    operation.updated_at = datetime.now(UTC)
    await session.commit()
    return {"phase": "complete"}


async def abort(session, revision: str) -> dict:
    """Reopen catalog and monitor changes without verifying the restarted monitors.

    For a release that cannot finish: monitors it restarted keep running as they
    are. Monitors it stopped and did not restart are stopped, since their launch
    names an image that may never run; they are reported so they can be started
    again from the workbench.
    """
    await lock_collection_configuration(session)
    operation = await session.get(DeploymentMaintenance, 1)
    if operation is None or operation.revision != revision:
        raise ValueError("No matching deployment maintenance operation")
    if operation.phase == "complete":
        return {"phase": "complete", "aborted": False}
    restarted, not_restarted = [], []
    for monitor in operation.monitors:
        if not (monitor.get("stopped") or operation.phase in {"stopped", "restarted"}):
            continue
        if monitor.get("config") is None:
            continue
        service_id = monitor["service_id"]
        await lock_execution_records(session, [service_id])
        service = await session.get(
            MonitoringService, service_id, with_for_update=True, populate_existing=True
        )
        if service is None:
            continue
        if monitor.get("restarted") or service.workload_id:
            restarted.append(service_id)
            continue
        complete_stop(service, RELEASE_ABORTED_DETAIL)
        await complete_stopped_runs(session, [service_id])
        not_restarted.append(service_id)
    aborted_phase = operation.phase
    operation.phase = "complete"
    operation.updated_at = datetime.now(UTC)
    await session.commit()
    return {
        "phase": "complete",
        "aborted": True,
        "aborted_phase": aborted_phase,
        "restarted": restarted,
        "not_restarted": not_restarted,
    }


async def run(action: str, revision: str) -> dict:
    sessions = get_async_session_local()
    async with sessions() as session:
        actions = {
            "reserve": reserve,
            "finish": finish,
            "finish-static": finish_static,
            "abort": abort,
        }
        if action in actions:
            return await actions[action](session, revision)
        if action in {"verify", "verify-active"}:
            for attempt in range(60):
                try:
                    return await (
                        verify_active(session)
                        if action == "verify-active"
                        else verify_restarted(session, revision)
                    )
                except ValueError:
                    await session.rollback()
                    if attempt == 59:
                        raise
                    await asyncio.sleep(5)
        if action == "status":
            operation = await session.get(DeploymentMaintenance, 1)
            return {
                "phase": operation.phase if operation else "complete",
                "revision": operation.revision if operation else None,
            }
        orchestration = RadarOrchestrationService(session)
        return await (
            begin(session, orchestration, revision)
            if action == "begin"
            else resume(session, orchestration, revision)
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=[
            "reserve",
            "begin",
            "resume",
            "verify",
            "verify-active",
            "finish",
            "finish-static",
            "abort",
            "status",
        ],
    )
    parser.add_argument("revision")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("revision must be a full commit SHA")
    try:
        print(json.dumps(asyncio.run(run(args.action, args.revision))))
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(1) from None
    except Exception:
        print(
            json.dumps(
                {"error": "Monitor maintenance failed; retry the recorded release."}
            )
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
