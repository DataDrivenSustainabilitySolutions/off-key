from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_domain.services.orchestration.radar import (
    RadarOrchestrationService,
)

from tests.support.orchestration import scalars_result


def _query_result(active_services):
    for index, service in enumerate(active_services):
        if not hasattr(service, "id"):
            service.id = f"existing-{index}"
    return scalars_result(all=active_services)


def _service_with_session(session):
    session.scalar.return_value = None
    session.scalars.return_value = MagicMock()
    session.scalars.return_value.all.return_value = []
    service = object.__new__(RadarOrchestrationService)
    service.session = session
    service.workloads = MagicMock()
    service.workloads.get_status_and_labels = AsyncMock(return_value=("running", {}))
    return service


def _launch(reading_id: str) -> dict:
    return {"pipeline": {"bindings": [{"slot_id": "in_1", "reading_id": reading_id}]}}


@pytest.mark.asyncio
async def test_sensor_claim_rejects_overlapping_reading_id():
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    session.execute.side_effect = [
        MagicMock(),
        _query_result(
            [
                SimpleNamespace(
                    stop_requested_at=None,
                    service_name="radar-existing",
                    topics=["telemetry/charger-1/L1"],
                    launch_config=_launch("charger-1-L1"),
                )
            ]
        ),
    ]
    service = _service_with_session(session)

    with pytest.raises(ValueError, match="one monitoring service"):
        await service._assert_topics_available(
            topics=["telemetry/charger-1/L1"],
            service_name="radar-new",
            reading_ids=["charger-1-L1"],
        )

    assert "pg_advisory_xact_lock" in str(session.execute.await_args_list[0].args[0])


@pytest.mark.asyncio
async def test_sensor_claim_allows_distinct_reading_ids():
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    session.execute.return_value = _query_result(
        [
            SimpleNamespace(
                stop_requested_at=None,
                service_name="radar-existing",
                topics=["telemetry/charger-1/#"],
                launch_config=_launch("charger-1-L1"),
            )
        ]
    )
    service = _service_with_session(session)

    await service._assert_topics_available(
        topics=["telemetry/charger-10/L1"],
        service_name="radar-new",
        reading_ids=["charger-10-L1"],
    )

    session.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_sensor_claim_ignores_current_container_for_idempotent_start():
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    session.execute.return_value = _query_result(
        [
            SimpleNamespace(
                stop_requested_at=None,
                service_name="radar-same",
                topics=["telemetry/+/#"],
                launch_config=_launch("charger-1-L1"),
            )
        ]
    )
    service = _service_with_session(session)

    await service._assert_topics_available(
        topics=["telemetry/charger-1/L1"],
        service_name="radar-same",
        reading_ids=["charger-1-L1"],
    )


@pytest.mark.asyncio
async def test_sensor_claim_stays_reserved_until_reconciliation_confirms_stop():
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    stale_service = SimpleNamespace(
        stop_requested_at=None,
        service_name="radar-dead",
        workload_id="missing-container",
        topics=["telemetry/charger-1/L1"],
        launch_config=_launch("charger-1-L1"),
        active=True,
        operational_status={},
        operational_stage="operational",
        operational_updated_at=None,
    )
    session.execute.return_value = _query_result([stale_service])
    service = _service_with_session(session)
    service.workloads.get_status_and_labels.return_value = ("not_found", {})

    with pytest.raises(ValueError, match="already watched by active service"):
        await service._assert_topics_available(
            topics=["telemetry/charger-1/L1"],
            service_name="radar-replacement",
            reading_ids=["charger-1-L1"],
        )

    service.workloads.get_status_and_labels.assert_not_awaited()


@pytest.mark.asyncio
async def test_shadow_monitor_can_share_readings_with_active_live_monitor():
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    live_service = SimpleNamespace(
        stop_requested_at=None,
        service_name="radar-live",
        workload_id="ctr-live",
        topics=["telemetry/charger-1/L1"],
        launch_config=_launch("charger-1-L1"),
        active=True,
        operational_status={},
        operational_stage="operational",
        operational_updated_at=None,
    )
    session.execute.return_value = _query_result([live_service])
    service = _service_with_session(session)

    await service._assert_topics_available(
        topics=["telemetry/charger-1/L1"],
        service_name="radar-shadow-candidate",
        reading_ids=["charger-1-L1"],
        shadow=True,
    )


@pytest.mark.asyncio
async def test_live_monitor_can_start_alongside_active_shadow_monitor():
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    shadow_launch = {**_launch("charger-1-L1"), "shadow": True}
    shadow_service = SimpleNamespace(
        stop_requested_at=None,
        service_name="radar-shadow",
        workload_id="ctr-shadow",
        topics=["telemetry/charger-1/L1"],
        launch_config=shadow_launch,
        active=True,
        operational_status={},
        operational_stage="operational",
        operational_updated_at=None,
    )
    session.execute.return_value = _query_result([shadow_service])
    service = _service_with_session(session)

    await service._assert_topics_available(
        topics=["telemetry/charger-1/L1"],
        service_name="radar-live",
        reading_ids=["charger-1-L1"],
        shadow=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("workload_status", ["error", "unknown", "no_tasks", "pending"])
async def test_unverified_or_starting_workload_keeps_sensor_claim(workload_status):
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    monitor = SimpleNamespace(
        id="existing-id",
        stop_requested_at=None,
        desired_state="running",
        lifecycle_version=1,
        active=True,
        service_name="existing",
        workload_id="ctr-1",
        topics=["telemetry/charger-1/L1"],
        launch_config=_launch("charger-1-L1"),
    )
    session.execute.return_value = _query_result([monitor])
    service = _service_with_session(session)
    service.workloads.get_status_and_labels.return_value = (workload_status, {})
    session.get.return_value = monitor

    with pytest.raises(ValueError, match="one monitoring service"):
        await service._assert_topics_available(
            topics=monitor.topics,
            service_name="replacement",
            reading_ids=["charger-1-L1"],
        )
    session.flush.assert_not_awaited()

    with pytest.raises(ValueError, match="not confirmed stopped"):
        await service._resolve_existing_service_request(
            existing_service=monitor,
            service_name="existing",
            topics=monitor.topics,
            strategy="static_baseline",
            model_type="pyod_iforest",
            config_fingerprint="fingerprint",
        )
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("desired_state", ["stopped", "deleted"])
async def test_a_running_workload_being_stopped_is_not_reused(desired_state):
    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    monitor = SimpleNamespace(
        id="existing-id",
        stop_requested_at=None,
        desired_state=desired_state,
        lifecycle_version=1,
        active=False,
        service_name="existing",
        workload_id="ctr-1",
        topics=["telemetry/charger-1/L1"],
    )
    service = _service_with_session(session)
    service.workloads.get_status_and_labels.return_value = ("running", {})
    session.get.return_value = monitor

    with pytest.raises(ValueError, match="is stopping"):
        await service._resolve_existing_service_request(
            existing_service=monitor,
            service_name="existing",
            topics=monitor.topics,
            strategy="static_baseline",
            model_type="pyod_iforest",
            config_fingerprint="fingerprint",
        )
