"""Tie every orchestrator and deploy-gate probe URL to a route its service serves."""

import importlib.util
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml
from aberration_core.roles import Role, build_role_app
from off_key_forecast.api import create_app as create_forecast_app
from off_key_forecast.config.config import ForecastSettings
from off_key_forecast.providers import naive_providers
from off_key_forecast.registry import ModelRegistry
from pydantic import SecretStr

from tests.support.env import (
    AUTH_ENVIRONMENT,
    DATABASE_ENVIRONMENT,
    EMAIL_ENVIRONMENT,
    set_environment,
)
from tests.support.http import asgi_client
from tests.support.runtime_cache import reset_runtime_caches_for_tests

ROOT = Path(__file__).resolve().parents[3]
URL = re.compile(r"https?://[^'\"\s]+")
# Probed applications in Compose and Swarm.
SERVICES = ("core", "forecast")
# Deploy-gate probe keys -> application name.
DEPLOY_GATE_APPS = {
    "schema": "core",
    "api": "core",
    "core": "core",
    "forecast": "forecast",
}
# Probe paths that are liveness-only (always 200 regardless of readiness state).
LIVENESS_PATHS = {("core", "/health"), ("forecast", "/health/live")}


def _healthcheck_urls(compose_file):
    services = yaml.safe_load((ROOT / compose_file).read_text())["services"]
    return {
        name: urlsplit(URL.search(service["healthcheck"]["test"][-1])[0])
        for name, service in services.items()
        if name in SERVICES and "healthcheck" in service
    }


def _healthcheck_paths(compose_file):
    return {name: url.path for name, url in _healthcheck_urls(compose_file).items()}


SWARM_COMPOSE = "infra/stack/docker-compose.swarm.yml"


def _liveness_probes():
    return sorted(
        (name, url.path) for name, url in _healthcheck_urls(SWARM_COMPOSE).items()
    )


def _deploy_gate_probes():
    spec = importlib.util.spec_from_file_location(
        "check_application", ROOT / "infra/scripts/check_application.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return sorted(
        (DEPLOY_GATE_APPS[key], urlsplit(url).path)
        for key, url in module.probe_endpoints({}).items()
    )


def _probes():
    return sorted(
        set(_healthcheck_paths("docker-compose.yml").items())
        | set(_deploy_gate_probes())
    )


def test_every_probed_service_is_covered():
    assert {name for name, _ in _probes()} == set(SERVICES)
    assert len(_deploy_gate_probes()) == len(DEPLOY_GATE_APPS)
    assert {name for name, _ in _liveness_probes()} == set(SERVICES)


def test_production_liveness_probes_use_each_service_port():
    ports = {name: url.port for name, url in _healthcheck_urls(SWARM_COMPOSE).items()}
    assert ports["core"] == 8000
    assert (
        ports["forecast"] == ForecastSettings.model_fields["FORECAST_API_PORT"].default
    )


@pytest.fixture
def applications(monkeypatch, tmp_path):
    set_environment(
        monkeypatch,
        {
            **AUTH_ENVIRONMENT,
            **EMAIL_ENVIRONMENT,
            **DATABASE_ENVIRONMENT,
            "APP_NAME": "off-key-test",
            "DEBUG": "false",
            "ANOMALY_ALERT_RECIPIENTS": "admin@example.com",
        },
    )
    monkeypatch.setattr(
        "off_key_core.config.env.load_dotenv", lambda *args, **kwargs: False
    )
    reset_runtime_caches_for_tests()
    core = build_role_app(
        frozenset({Role.API, Role.CONTROL, Role.INGEST}),
        bootstrap_schema_on_start=False,
    )

    def _set_core_ready(ready: bool) -> None:
        core.state.schema_ready = ready
        core.state.ready = ready

    readiness = {
        "core": _set_core_ready,
        "forecast": lambda ready: None,
    }
    # Its probe needs no token, although every other route does.
    forecast = create_forecast_app(
        ModelRegistry(naive_providers((1,)), tmp_path), SecretStr("probe-test-token")
    )
    yield (
        {
            "core": core,
            "forecast": forecast,
        },
        readiness,
    )
    reset_runtime_caches_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("name,path", _probes())
async def test_probe_answers_ready_only_when_service_is_ready(applications, name, path):
    apps, set_ready = applications
    async with asgi_client(apps[name]) as client:
        set_ready[name](False)
        not_ready = await client.get(path)
        set_ready[name](True)
        ready = await client.get(path)

    # A liveness-only probe always answers; readiness probes must gate on state.
    expected = 200 if (name, path) in LIVENESS_PATHS else 503
    assert not_ready.status_code == expected, not_ready.text
    assert ready.status_code == 200, ready.text


@pytest.mark.asyncio
@pytest.mark.parametrize("name,path", _liveness_probes())
async def test_liveness_probe_answers_while_the_service_is_not_ready(
    applications, name, path
):
    apps, set_ready = applications
    async with asgi_client(apps[name]) as client:
        set_ready[name](False)
        response = await client.get(path)

    assert response.status_code == 200, response.text
