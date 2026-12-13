"""Static releases check existing monitors without replacing or mutating them."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aberration_core import deployment


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (None, None),
        ("ended", "its run ended"),
        ("failed", "its run ended (Detector crashed)"),
        ("inactive", "it is stopped"),
        ("silent", "has not reported since it started"),
        ("stale", "last reported 3600 seconds ago"),
        ("degraded", "is degraded (Monitored inputs are stale)"),
        ("quiet", None),
        ("quiet-with-gaps", "is degraded (Monitored inputs are missing)"),
        ("missing", "it has no run"),
    ],
)
async def test_static_verification_requires_live_healthy_existing_monitors(
    fault, reason
):
    run = SimpleNamespace(ended_at=None, status="running", error=None)
    service = SimpleNamespace(
        active=True,
        operational_updated_at=datetime.now(UTC),
        operational_stage="running",
        operational_status={},
    )
    if fault == "ended":
        run.ended_at = datetime.now(UTC)
    elif fault == "failed":
        run.status = "failed"
        run.error = "Detector crashed"
    elif fault == "inactive":
        service.active = False
    elif fault == "silent":
        service.operational_updated_at = None
    elif fault == "stale":
        service.operational_updated_at -= timedelta(hours=1)
    elif fault == "degraded":
        service.operational_stage = "degraded"
        service.operational_status = {"detail": "Monitored inputs are stale"}
    elif fault and fault.startswith("quiet"):
        # The sources sent nothing since the worker started; it waits for them.
        service.operational_stage = "degraded"
        service.operational_status = {
            "detail": "Monitored inputs are missing",
            "activity": {"inputs_stalled": True, "inference_stalled": True},
            "coverage": {"has_gaps": fault == "quiet-with-gaps"},
        }
    result = MagicMock()
    result.all.return_value = ["existing-monitor"]
    session = SimpleNamespace(
        scalars=AsyncMock(return_value=result),
        scalar=AsyncMock(return_value=None if fault == "missing" else run),
        get=AsyncMock(return_value=service),
        commit=AsyncMock(),
        delete=AsyncMock(),
    )
    if reason:
        with pytest.raises(ValueError, match="healthy runtime") as error:
            await deployment.verify_active(session)
        assert reason in str(error.value)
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
        container_id="original-worker",
        stop_requested_at=None,
        active=True,
        operational_updated_at=datetime.now(UTC),
        operational_stage="waiting_for_data",
        operational_status={},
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
        service.container_id = "new-worker"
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
        assert service.container_id == "original-worker"
