"""Tests for aberration-core roles, probes, startup/shutdown ordering, and CLI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aberration_core import cli as core_cli
from aberration_core import roles as core_roles
from aberration_core.roles import Role, build_role_app, parse_roles
from fastapi.testclient import TestClient
from off_key_api_gateway.settings import AppSettings
from off_key_domain.config.config import RadarWorkloadLifecycle


@asynccontextmanager
async def fake_probe(app):
    yield


def test_parse_roles_supports_all_single_and_compound_roles():
    assert parse_roles("all") == frozenset({Role.API, Role.CONTROL, Role.INGEST})
    assert parse_roles("api") == frozenset({Role.API})
    assert parse_roles("control, ingest") == frozenset({Role.CONTROL, Role.INGEST})
    assert parse_roles("migrate") == frozenset({Role.MIGRATE})


@pytest.mark.parametrize("raw", ["", " , ", "unknown", "migrate,api", "all,migrate"])
def test_parse_roles_rejects_invalid_combinations(raw: str):
    with pytest.raises(ValueError):
        parse_roles(raw)


def test_role_all_starts_schema_control_ingest_api_in_order_and_stops_in_reverse(
    monkeypatch,
):
    events: list[str] = []

    async def fake_bootstrap():
        events.append("schema:start")

    @asynccontextmanager
    async def fake_control(app, config):
        events.append("control:start")
        try:
            yield
        finally:
            events.append("control:stop")

    @asynccontextmanager
    async def fake_ingest(app):
        events.append("ingest:start")
        try:
            yield
        finally:
            events.append("ingest:stop")

    @asynccontextmanager
    async def fake_gateway(app):
        events.append("api:start")
        try:
            yield
        finally:
            events.append("api:stop")

    monkeypatch.setattr(core_roles, "wait_and_bootstrap_schema", fake_bootstrap)
    monkeypatch.setattr(core_roles, "_probe_lifespan", fake_probe)
    monkeypatch.setattr(core_roles, "_control_lifespan", fake_control)
    monkeypatch.setattr(core_roles, "_ingest_lifespan", fake_ingest)
    monkeypatch.setattr(core_roles, "gateway_lifespan", fake_gateway)
    monkeypatch.setattr(
        core_roles,
        "get_tactic_settings",
        lambda: SimpleNamespace(
            config=SimpleNamespace(
                radar_workload_lifecycle=RadarWorkloadLifecycle.PERSISTENT
            )
        ),
    )

    app = build_role_app(
        parse_roles("all"),
        app_settings=AppSettings(APP_NAME="aberration-test"),
    )

    # Before lifespan runs, probes fail closed.
    bare = TestClient(app)
    assert bare.get("/ready").status_code == 503
    assert bare.get("/ready/schema").status_code == 503

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "healthy", "service": "aberration-core"}

        ready = client.get("/ready")
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "service": "aberration-core",
            "roles": ["api", "control", "ingest"],
        }

        schema_ready = client.get("/ready/schema")
        assert schema_ready.status_code == 200
        assert schema_ready.json() == {"status": "ready", "schema_ready": True}

        # Public OpenAPI stays cleanly scoped to API routes (internal probes excluded).
        paths = client.get("/openapi.json").json()["paths"]
        assert "/health" in paths
        assert "/ready" not in paths
        assert "/ready/schema" not in paths

    assert events == [
        "schema:start",
        "control:start",
        "ingest:start",
        "api:start",
        "api:stop",
        "ingest:stop",
        "control:stop",
    ]


def test_worker_only_role_exposes_only_health_and_readiness_probes(monkeypatch):
    events: list[str] = []

    @asynccontextmanager
    async def fake_control(app, config):
        events.append("control:start")
        try:
            yield
        finally:
            events.append("control:stop")

    monkeypatch.setattr(core_roles, "_control_lifespan", fake_control)
    monkeypatch.setattr(core_roles, "_probe_lifespan", fake_probe)
    monkeypatch.setattr(
        core_roles,
        "get_tactic_settings",
        lambda: SimpleNamespace(
            config=SimpleNamespace(
                radar_workload_lifecycle=RadarWorkloadLifecycle.PERSISTENT
            )
        ),
    )

    app = build_role_app(parse_roles("control"), bootstrap_schema_on_start=False)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 200
        assert client.get("/ready/schema").status_code == 200
        assert client.get("/v1/detectors").status_code == 404
        assert client.get("/openapi.json").status_code == 404

    assert events == ["control:start", "control:stop"]


def test_cli_migrate_role_runs_one_shot_and_exits_without_uvicorn(monkeypatch):
    ran: list[str] = []
    monkeypatch.setattr(core_cli, "start_service", lambda *a, **kw: ran.append("start"))
    monkeypatch.setattr(
        core_cli,
        "_run_migrate",
        AsyncMock(side_effect=lambda: ran.append("migrate")),
    )
    monkeypatch.setattr(
        core_cli.uvicorn,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("uvicorn must not run")),
    )

    core_cli.main(["--role", "migrate"])
    assert ran == ["start", "migrate"]


def test_cli_api_role_runs_uvicorn_with_root_path(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(core_cli, "start_service", lambda *a, **kw: None)
    monkeypatch.setattr(
        core_cli,
        "get_logging_settings",
        lambda: SimpleNamespace(LOG_LEVEL="INFO"),
    )
    sentinel_app = object()
    monkeypatch.setattr(
        core_cli,
        "build_role_app",
        lambda roles, **kw: captured.update(roles=roles, **kw) or sentinel_app,
    )
    monkeypatch.setattr(
        core_cli.uvicorn,
        "run",
        lambda app, **kw: captured.update(app=app, uvicorn=kw),
    )

    core_cli.main(
        [
            "--role",
            "api",
            "--host",
            "127.0.0.1",
            "--port",
            "8123",
            "--root-path",
            "/api",
            "--skip-schema-bootstrap",
        ]
    )
    assert captured["roles"] == frozenset({Role.API})
    assert captured["bootstrap_schema_on_start"] is False
    assert captured["app"] is sentinel_app
    assert captured["uvicorn"]["host"] == "127.0.0.1"
    assert captured["uvicorn"]["port"] == 8123
    assert captured["uvicorn"]["root_path"] == "/api"
