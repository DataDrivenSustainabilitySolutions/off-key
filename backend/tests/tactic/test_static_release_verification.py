"""Static releases check existing monitors without replacing or mutating them."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aberration_core import deployment


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", [None, "ended", "failed", "inactive", "stale", "degraded", "missing"]
)
async def test_static_verification_requires_live_healthy_existing_monitors(fault):
    run = SimpleNamespace(ended_at=None, status="running")
    service = SimpleNamespace(
        active=True,
        operational_updated_at=datetime.now(UTC),
        operational_stage="running",
    )
    if fault == "ended":
        run.ended_at = datetime.now(UTC)
    elif fault == "failed":
        run.status = "failed"
    elif fault == "inactive":
        service.active = False
    elif fault == "stale":
        service.operational_updated_at -= timedelta(hours=1)
    elif fault == "degraded":
        service.operational_stage = "degraded"
    result = MagicMock()
    result.all.return_value = ["existing-monitor"]
    session = SimpleNamespace(
        scalars=AsyncMock(return_value=result),
        scalar=AsyncMock(return_value=None if fault == "missing" else run),
        get=AsyncMock(return_value=service),
        commit=AsyncMock(),
        delete=AsyncMock(),
    )
    if fault:
        with pytest.raises(ValueError, match="healthy runtime"):
            await deployment.verify_active(session)
    else:
        assert await deployment.verify_active(session) == {"verified": 1}
    session.commit.assert_not_called()
    session.delete.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    [
        None,
        "wrong-release",
        "wrong-phase",
        "stopped",
        "restarted",
        "changed-worker",
        "unhealthy",
    ],
)
async def test_static_completion_requires_its_own_reservation_and_original_workers(
    monkeypatch, fault
):
    monkeypatch.setattr(deployment, "lock_collection_configuration", AsyncMock())
    monitor = {
        "service_id": "monitor",
        "workload_id": "original-worker",
        "active": True,
        "stopped": False,
        "restarted": False,
    }
    operation = SimpleNamespace(
        revision="a" * 40, phase="quiescing", monitors=[monitor]
    )
    service = SimpleNamespace(
        workload_id="original-worker",
        stop_requested_at=None,
        active=True,
        operational_updated_at=datetime.now(UTC),
        operational_stage="waiting_for_data",
    )
    if fault == "wrong-release":
        operation.revision = "b" * 40
    elif fault == "wrong-phase":
        operation.phase = "stopped"
    elif fault == "stopped":
        monitor["stopped"] = True
    elif fault == "restarted":
        monitor["restarted"] = True
    elif fault == "changed-worker":
        service.workload_id = "new-worker"
    elif fault == "unhealthy":
        service.operational_updated_at -= timedelta(hours=1)
    session = SimpleNamespace(
        get=AsyncMock(
            side_effect=lambda model, *args, **kwargs: (
                operation if model is deployment.DeploymentMaintenance else service
            )
        ),
        scalar=AsyncMock(return_value=SimpleNamespace(ended_at=None, status="running")),
        commit=AsyncMock(),
    )
    if fault:
        with pytest.raises(ValueError):
            await deployment.finish_static(session, "a" * 40)
        session.commit.assert_not_called()
    else:
        assert await deployment.finish_static(session, "a" * 40) == {
            "phase": "complete"
        }
        session.commit.assert_awaited_once()
        assert service.workload_id == "original-worker"


@pytest.mark.asyncio
async def test_verify_monitor_accepts_component_graph_without_pipeline_run():
    service = SimpleNamespace(
        active=True,
        operational_updated_at=datetime.now(UTC),
        operational_stage="running",
        launch_config={"component_graph": {"graph": {"schema": "aberration.graph/1"}}},
    )
    session = SimpleNamespace(
        scalar=AsyncMock(return_value=None),
        get=AsyncMock(return_value=service),
    )
    await deployment.verify_monitor(session, "cg-monitor")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "detail", ["Monitored inputs are stale", "Monitored inputs are missing"]
)
async def test_verify_monitor_accepts_degraded_when_only_inputs_are_quiet(detail):
    service = SimpleNamespace(
        active=True,
        operational_updated_at=datetime.now(UTC),
        operational_stage="degraded",
        operational_status={
            "stage": "degraded",
            "detail": detail,
            "activity": {
                "inputs_stalled": True,
                "inference_stalled": True,
                "persistence_stalled": False,
            },
            "coverage": {"has_gaps": False},
        },
        launch_config={"component_graph": {"graph": {"schema": "aberration.graph/1"}}},
    )
    session = SimpleNamespace(
        scalar=AsyncMock(return_value=None),
        get=AsyncMock(return_value=service),
    )
    await deployment.verify_monitor(session, "cg-monitor")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operational_status",
    [
        None,
        {
            "stage": "degraded",
            "detail": "RADAR runtime is degraded",
            "activity": {
                "inputs_stalled": True,
                "inference_stalled": True,
                "persistence_stalled": False,
            },
        },
        {
            "stage": "degraded",
            "detail": "Monitored inputs are stale",
            "activity": {
                "inputs_stalled": True,
                "inference_stalled": True,
                "persistence_stalled": True,
            },
        },
        {
            "stage": "degraded",
            "detail": "No successful inference while every reading was current",
            "activity": {
                "inputs_stalled": False,
                "inference_stalled": True,
                "persistence_stalled": False,
            },
        },
        {
            "stage": "degraded",
            "detail": "Monitored inputs are stale",
            "activity": {
                "inputs_stalled": True,
                "inference_stalled": True,
                "persistence_stalled": False,
            },
            "coverage": {"has_gaps": True},
        },
        {
            "stage": "degraded",
            "detail": "Monitored inputs are stale",
            "error": "detector failed",
            "activity": {
                "inputs_stalled": True,
                "inference_stalled": True,
                "persistence_stalled": False,
            },
        },
    ],
)
async def test_verify_monitor_rejects_runtime_degraded_monitor(operational_status):
    service = SimpleNamespace(
        active=True,
        operational_updated_at=datetime.now(UTC),
        operational_stage="degraded",
        operational_status=operational_status,
        launch_config={"component_graph": {"graph": {"schema": "aberration.graph/1"}}},
    )
    session = SimpleNamespace(
        scalar=AsyncMock(return_value=None),
        get=AsyncMock(return_value=service),
    )
    with pytest.raises(ValueError):
        await deployment.verify_monitor(session, "cg-monitor")
