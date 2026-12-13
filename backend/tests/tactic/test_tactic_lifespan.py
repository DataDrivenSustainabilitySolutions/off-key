"""The core control and ingest roles start and stop background resources reliably."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aberration_core import cli as core_cli
from aberration_core import roles as core_roles
from fastapi import FastAPI
from off_key_domain.config import RadarWorkloadLifecycle


def _config() -> SimpleNamespace:
    return SimpleNamespace(
        radar_workload_lifecycle=RadarWorkloadLifecycle.EPHEMERAL,
        reconciliation_enabled=True,
        reconciliation_interval=60,
        terminal_service_retention_hours=24,
    )


@asynccontextmanager
async def _no_database_probe(_app):
    yield


def _install_lifecycle_fakes(monkeypatch):
    config = _config()
    monkeypatch.setattr(core_roles, "_probe_lifespan", _no_database_probe)
    reconciliation = MagicMock()
    reconciliation.start = AsyncMock()
    reconciliation.stop = AsyncMock()
    teardown = AsyncMock()
    supervisor = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    collector = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())

    monkeypatch.setattr(
        core_roles,
        "get_tactic_settings",
        lambda: SimpleNamespace(config=config),
    )
    monkeypatch.setattr(
        core_roles,
        "RadarStatusReconciliationService",
        lambda **_kwargs: reconciliation,
    )
    monkeypatch.setattr(
        core_roles,
        "_teardown_ephemeral_radar_workloads",
        teardown,
    )
    monkeypatch.setattr(
        core_roles,
        "PipelineActivationSupervisor",
        lambda _workloads: supervisor,
    )
    monkeypatch.setattr(core_roles, "SystemCollector", lambda **_kwargs: collector)
    monkeypatch.setattr(core_roles, "BrokerRouteAccess", lambda _settings: object())
    monkeypatch.setattr(core_roles, "get_system_live_settings", lambda: None)
    notifier = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    monkeypatch.setattr(core_roles, "AlarmNotifier", lambda **_kwargs: notifier)
    return reconciliation, teardown


@pytest.mark.asyncio
async def test_lifespan_releases_resources_when_serving_raises(monkeypatch):
    reconciliation, teardown = _install_lifecycle_fakes(monkeypatch)
    app = FastAPI()
    lifespan = core_roles._compose_lifespan(
        frozenset({core_roles.Role.CONTROL, core_roles.Role.INGEST}),
        schema=None,
    )

    with pytest.raises(RuntimeError, match="request handling failed"):
        async with lifespan(app):
            assert app.state.ready is True
            raise RuntimeError("request handling failed")

    reconciliation.start.assert_awaited_once()
    reconciliation.stop.assert_awaited_once()
    assert teardown.await_args_list[0].kwargs["phase"] == "startup"
    assert teardown.await_args_list[1].kwargs["phase"] == "shutdown"
    assert app.state.ready is False


@pytest.mark.asyncio
async def test_a_failed_startup_is_never_ready_and_tears_nothing_down_twice(
    monkeypatch,
):
    reconciliation, teardown = _install_lifecycle_fakes(monkeypatch)
    teardown.side_effect = ConnectionError("database unavailable")
    app = FastAPI()
    lifespan = core_roles._compose_lifespan(
        frozenset({core_roles.Role.CONTROL, core_roles.Role.INGEST}),
        schema=None,
    )

    with pytest.raises(ConnectionError, match="database unavailable"):
        async with lifespan(app):
            pytest.fail("startup should not complete")

    reconciliation.start.assert_not_awaited()
    teardown.assert_awaited_once()
    assert app.state.ready is False


def _record_lifecycle(monkeypatch):
    """Fake every long-lived service and record start and stop calls in order."""
    calls: list[str] = []
    reconciliation, teardown = _install_lifecycle_fakes(monkeypatch)

    def recorder(name):
        return AsyncMock(side_effect=lambda *args, **kwargs: calls.append(name))

    reconciliation.stop = recorder("reconciliation.stop")
    teardown.side_effect = lambda phase: calls.append(f"teardown.{phase}")

    supervisor = SimpleNamespace(
        start=recorder("supervisor.start"), stop=recorder("supervisor.stop")
    )
    collector = SimpleNamespace(
        start=recorder("collector.start"), stop=recorder("collector.stop")
    )
    notifier = SimpleNamespace(
        start=recorder("notifier.start"), stop=recorder("notifier.stop")
    )
    monkeypatch.setattr(core_roles, "AlarmNotifier", lambda **kwargs: notifier)
    monkeypatch.setattr(
        core_roles, "PipelineActivationSupervisor", lambda workloads: supervisor
    )
    monkeypatch.setattr(core_roles, "SystemCollector", lambda **kwargs: collector)
    monkeypatch.setattr(core_roles, "BrokerRouteAccess", lambda settings: object())
    monkeypatch.setattr(core_roles, "get_system_live_settings", lambda: None)
    return calls


@pytest.mark.asyncio
async def test_lifespan_stops_services_in_a_fixed_order(monkeypatch):
    calls = _record_lifecycle(monkeypatch)
    app = FastAPI()
    lifespan = core_roles._compose_lifespan(
        frozenset({core_roles.Role.CONTROL, core_roles.Role.INGEST}),
        schema=None,
    )

    async with lifespan(app):
        calls.append("serving")

    assert calls == [
        "teardown.startup",
        "supervisor.start",
        "notifier.start",
        "collector.start",
        "serving",
        "collector.stop",
        "notifier.stop",
        "supervisor.stop",
        "reconciliation.stop",
        "teardown.shutdown",
    ]
    assert app.state.ready is False
    for attribute in (
        "alarm_notifier",
        "reconciliation_service",
        "pipeline_activation_supervisor",
        "system_collector",
    ):
        assert getattr(app.state, attribute) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("demo", "enabled"), [("false", True), ("true", False)])
async def test_the_control_role_emails_alarms_except_on_the_demo(
    monkeypatch, demo, enabled
):
    _install_lifecycle_fakes(monkeypatch)
    notifiers = []
    monkeypatch.setattr(
        core_roles,
        "AlarmNotifier",
        lambda **kwargs: (
            notifiers.append(kwargs)
            or SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        ),
    )
    monkeypatch.setenv("DEMO_MODE", demo)
    monkeypatch.setenv("DEMO_VIEWER_EMAIL", "viewer@example.com")
    monkeypatch.setenv("DEMO_VIEWER_PASSWORD", "x" * 40)
    lifespan = core_roles._compose_lifespan(
        frozenset({core_roles.Role.CONTROL}), bootstrap_schema_on_start=False
    )

    async with lifespan(FastAPI()):
        pass

    assert notifiers == [{"enabled": enabled}]


def test_main_keeps_the_service_logging_config(monkeypatch):
    """uvicorn must not replace the YAML handlers with its default config."""
    app = object()
    run = MagicMock()
    monkeypatch.setattr(core_cli, "start_service", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        core_cli,
        "get_logging_settings",
        lambda: SimpleNamespace(LOG_LEVEL="WARNING"),
    )
    monkeypatch.setattr(core_cli, "build_role_app", lambda *args, **kwargs: app)
    monkeypatch.setattr(core_cli.uvicorn, "run", run)

    core_cli.main(["--role", "control,ingest", "--host", "127.0.0.1", "--port", "8001"])

    run.assert_called_once_with(
        app,
        host="127.0.0.1",
        port=8001,
        root_path="",
        log_level="warning",
        log_config=None,
    )
