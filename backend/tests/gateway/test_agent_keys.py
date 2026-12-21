"""What the API lets an agent's key do."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from off_key_api_gateway import providers
from off_key_api_gateway.api import access
from off_key_api_gateway.api.rate_limiter import limiter
from off_key_core.auth.agents import new_agent_key
from off_key_core.schemas.agents import AgentProfile
from off_key_core.schemas.components import ComponentGraphMonitorStarted

from tests.support.gateway import (
    AGENT_KEY,
    BY_KEY,
    BY_MEMBER,
    Callers,
    agent,
    gateway_app,
    member,
    returning,
)
from tests.support.http import asgi_client

NEEDS_A_MEMBER = "A key for an agent cannot do this. It needs a member."


class Services:
    """Every provider replaced by a mock that records what it was asked."""

    def __init__(self):
        self.mocks = {
            provider: AsyncMock(name=provider.__name__)
            for provider in (
                providers.get_component_graph_monitor_starter,
                providers.get_agent_service,
                providers.get_member_service,
                providers.get_favorite_service,
                providers.get_system_service,
                providers.get_radar_orchestration_service,
                providers.get_alarm_service,
                providers.get_dojo_datasets,
                providers.get_dojo_labels,
                providers.get_dojo_runs,
            )
        }

    def overrides(self):
        return {provider: returning(mock) for provider, mock in self.mocks.items()}

    def of(self, provider):
        return self.mocks[provider]

    def asked(self):
        return [call for mock in self.mocks.values() for call in mock.mock_calls]


@pytest.fixture
def services():
    return Services()


@pytest.fixture
def gateway(services):
    yield gateway_app(overrides=services.overrides())
    limiter.reset()


@pytest.mark.asyncio
async def test_a_key_reads_and_checks_a_design_as_itself(
    gateway, services, monkeypatch
):
    Callers(monkeypatch, agent=agent())
    async with asgi_client(gateway) as client:
        me = await client.get("/v1/agents/me", headers=BY_KEY)
        assert me.status_code == 200
        assert AgentProfile.model_validate(me.json()).name == "Designer"
    assert services.asked() == []


@pytest.mark.asyncio
async def test_a_key_is_refused_wherever_a_route_is_not_open_to_it(
    gateway, services, monkeypatch
):
    Callers(monkeypatch, agent=agent(starts="live"))
    closed = (
        ("GET", "/me"),
        ("GET", "/favorites"),
        ("POST", "/favorites"),
        ("GET", "/catalogue"),
        ("PUT", "/catalogue"),
        ("PUT", "/recording"),
        ("GET", "/storage"),
        ("POST", "/live/views"),
        ("PATCH", "/monitors/example"),
        ("DELETE", "/monitors/example"),
        ("POST", "/alarms"),
        ("DELETE", "/alarms/example"),
        ("PATCH", "/dojo/datasets/example"),
        ("POST", "/dojo/datasets/example/labels"),
        ("POST", "/dojo/runs/example/promote"),
        ("GET", "/members"),
        ("POST", "/invitations"),
        ("PATCH", "/members/19"),
        ("GET", "/roles"),
        ("POST", "/roles"),
        ("GET", "/agents"),
        ("POST", "/agents"),
        ("PATCH", "/agents/4"),
        ("DELETE", "/agents/4"),
    )
    async with asgi_client(gateway) as client:
        for method, path in closed:
            response = await client.request(
                method, "/v1" + path, headers=BY_KEY, json={}
            )
            assert (response.status_code, response.json()["detail"]) == (
                403,
                NEEDS_A_MEMBER,
            ), f"{method} {path}"
    assert services.asked() == []


@pytest.mark.asyncio
async def test_a_key_starts_a_service_only_when_it_may(gateway, services, monkeypatch):
    start = {
        "display_name": "Pump vibration",
        "graph": {
            "format": "aberration.graph/1",
            "title": "Pump vibration",
            "inputs": [{"id": "x", "reading": {"id": "reading-1"}}],
            "nodes": [
                {
                    "id": "rule",
                    "component": "zscore-rule@0.1.0",
                    "digest": "sha256:" + "a" * 64,
                }
            ],
            "wires": [{"from": "x", "to": "rule.x"}],
        },
        "bindings": {"x": ["reading-1"]},
        "shadow": False,
    }
    key = agent()
    starter = services.of(providers.get_component_graph_monitor_starter)
    starter.return_value = ComponentGraphMonitorStarted(
        monitor_id="service-1",
        display_name="Pump vibration",
        reading_ids=["reading-1"],
        shadow=False,
        stage="starting",
    )
    Callers(monkeypatch, agent=key)
    async with asgi_client(gateway) as client:
        refused = await client.post(
            "/v1/monitors/component-graph", headers=BY_KEY, json=start
        )
        assert refused.status_code == 403
        assert "may not start" in refused.json()["detail"]
        assert services.asked() == []
        # The grant is read with every request, so it holds from the next one.
        key.starts = "live"
        started = await client.post(
            "/v1/monitors/component-graph", headers=BY_KEY, json=start
        )
        assert started.status_code == 201
        assert started.json()["monitor_id"] == "service-1"


@pytest.mark.asyncio
async def test_a_key_stops_only_its_own_shadow_monitors(gateway, services, monkeypatch):
    key = agent(starts="shadow")
    orchestration = services.of(providers.get_radar_orchestration_service)
    orchestration.stop_monitor_as.return_value = True
    Callers(monkeypatch, agent=key)
    async with asgi_client(gateway) as client:
        stopped = await client.post(
            "/v1/monitors/service-1/stop", headers=BY_KEY, json={"note": "Too noisy."}
        )
        assert stopped.status_code == 200
        key.starts = "nothing"
        refused = await client.post(
            "/v1/monitors/service-1/stop", headers=BY_KEY, json={"note": "Again."}
        )
        assert refused.status_code == 403
    (call,) = orchestration.stop_monitor_as.await_args_list
    assert call.args == ("service-1", key, "Too noisy.")


@pytest.mark.asyncio
async def test_a_revoked_or_unknown_key_is_nobody(gateway, services, monkeypatch):
    Callers(monkeypatch, agent=agent())
    other = {"Authorization": f"Bearer {new_agent_key()}"}
    async with asgi_client(gateway) as client:
        for path in ("/agents/me", "/devices", "/components"):
            response = await client.get("/v1" + path, headers=other)
            assert response.status_code == 401
    assert services.asked() == []


@pytest.mark.asyncio
async def test_members_manage_keys_and_have_no_agent_profile(
    gateway, services, monkeypatch
):
    keys = services.of(providers.get_agent_service)
    keys.create.return_value = (agent(), AGENT_KEY)
    Callers(monkeypatch, agent=agent(), member=member("admin"))
    async with asgi_client(gateway) as client:
        response = await client.post(
            "/v1/agents", headers=BY_MEMBER, json={"name": "Designer"}
        )
        assert response.status_code == 201 and response.json()["key"] == AGENT_KEY
        mine = await client.get("/v1/agents/me", headers=BY_MEMBER)
        assert mine.status_code == 403
    assert keys.create.await_args.args[0].name == "Designer"
    assert [call[0] for call in services.asked()] == ["create"]

    keys.reset_mock()
    Callers(monkeypatch, agent=agent(), member=member())
    async with asgi_client(gateway) as client:
        for method, path in (
            ("GET", "/agents"),
            ("POST", "/agents"),
            ("PATCH", "/agents/4"),
            ("DELETE", "/agents/4"),
        ):
            response = await client.request(
                method, "/v1" + path, headers=BY_MEMBER, json={"name": "x"}
            )
            assert response.status_code == 403, path
    assert keys.mock_calls == []


def test_an_agent_never_shares_a_members_rate_limit():
    request = SimpleNamespace(state=SimpleNamespace())
    assert access.caller_key(member(id=4), request) == "4"
    assert access.caller_key(agent(), request) == "agent-4"
    request.state.acting_for = access.ActingFor(7, frozenset())
    assert access.caller_key(agent(), request) == "agent-4-for-7"
