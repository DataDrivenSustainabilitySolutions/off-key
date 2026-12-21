"""The API as an MCP server: what an agent's key finds at `/v1/mcp`."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from off_key_api_gateway import providers
from off_key_api_gateway.api import mcp_tools
from off_key_api_gateway.api.rate_limiter import limiter
from off_key_api_gateway.app import build_app
from off_key_api_gateway.settings import AppSettings
from off_key_core.auth.agents import new_agent_key
from off_key_core.db.base import get_db_async
from off_key_core.db.models import Agent
from off_key_domain.errors import InfrastructureError

from tests.support.gateway import BY_KEY, BY_MEMBER, Callers, agent, member, returning

URL = "http://gateway/v1/mcp"
THEN = datetime(2026, 3, 1, tzinfo=UTC).isoformat()
SAID = "2026-03-01T00:00:00Z"  # THEN, as an answer of the API writes it
LATER = datetime(2026, 3, 1, 1, tzinfo=UTC).isoformat()
WITHOUT_THE_GRANT = [
    "get_access",
    "list_devices",
    "list_readings",
    "profile_reading",
    "replay_graph",
    "delete_mine",
    "get_dataset",
    "get_dataset_values",
    "profile_series",
    "propose_labels",
    "list_monitors",
    "get_monitor",
    "get_values",
    "get_monitor_alarms",
    "find_alarms",
    "list_conversations",
    "read_conversation",
    "reply_to_conversation",
    "read_library",
    "download_host_model",
    "get_component_template",
    "write_component",
    "replay_component",
    "request_component_review",
    "list_saved_graphs",
    "get_saved_graph",
    "save_graph",
    "get_system_health",
]


class Stores:
    """What the routes behind the tools read and change, each a mock that
    records what it was asked."""

    def __init__(self):
        self.data = AsyncMock()
        self.data.device_readings = MagicMock()
        self.monitors = AsyncMock()
        self.datasets = AsyncMock()
        self.labels = AsyncMock()
        self.pending = AsyncMock()
        self.conversations = AsyncMock()
        self.alarms = AsyncMock()
        self.system = AsyncMock()
        self.components = AsyncMock()
        self.graphs = AsyncMock()

    def overrides(self) -> dict:
        return {
            get_db_async: returning(AsyncMock()),
            providers.get_catalogue_data_service: returning(self.data),
            providers.get_radar_orchestration_service: returning(self.monitors),
            providers.get_dojo_datasets: returning(self.datasets),
            providers.get_dojo_labels: returning(self.labels),
            providers.get_dojo_pending_labels: returning(self.pending),
            providers.get_conversation_service: returning(self.conversations),
            providers.get_alarm_service: returning(self.alarms),
            providers.get_system_service: returning(self.system),
            providers.get_component_library: returning(self.components),
            providers.get_saved_graph_library: returning(self.graphs),
        }

    def asked(self) -> list:
        return [call for store in vars(self).values() for call in store.mock_calls]


@pytest.fixture
def stores():
    return Stores()


@pytest.fixture
def key(monkeypatch) -> Agent:
    """The agent behind ``BY_KEY``; a member signs in with ``BY_MEMBER``."""
    held = agent()
    Callers(monkeypatch, agent=held, member=member())
    return held


@pytest.fixture
def gateway(stores):
    limiter.reset()
    app = build_app(AppSettings(APP_NAME="off-key-test"))
    app.dependency_overrides |= stores.overrides()
    yield app
    limiter.reset()


@pytest.fixture
def no_pause(monkeypatch):
    """A tool that waits for something to finish asks again at once."""
    monkeypatch.setattr(mcp_tools, "PAUSE", 0.0)


@asynccontextmanager
async def running(app, headers=None):
    """The gateway as it runs, behind a client that sends ``headers``."""
    client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), headers=headers
    )
    async with app.router.lifespan_context(app), client:
        yield client


@asynccontextmanager
async def connected(app):
    """An MCP session with the gateway, as the client of an agent holds it."""
    async with (
        running(app, BY_KEY) as http,
        Client(streamable_http_client(URL, http_client=http)) as client,
    ):
        yield client


def said(result):
    """What a tool answered: its JSON, or the words of a refusal."""
    [content] = result.content
    answer = json.loads(content.text)
    return answer["error"] if result.is_error else answer


@pytest.mark.asyncio
async def test_an_agent_finds_the_tools_its_key_allows(gateway, key):
    async with connected(gateway) as client:
        assert client.server_info.name == "off-key"
        assert client.instructions == mcp_tools.INSTRUCTIONS
        tools = (await client.list_tools()).tools
        # The grant is read with every request, so it holds from the next one.
        key.starts = "shadow"
        in_shadow = (await client.list_tools()).tools
        key.starts = "live"
        granted = (await client.list_tools()).tools

    assert [tool.name for tool in tools] == WITHOUT_THE_GRANT
    # A key that starts in shadow only has the same tools as one that starts live.
    assert in_shadow == granted
    assert [tool.name for tool in granted] == [
        *WITHOUT_THE_GRANT,
        "start_component_graph_monitor",
        "stop_monitor",
    ]
    for tool in granted:
        assert tool.description == " ".join(tool.description.split()) != "", tool.name
        assert tool.input_schema["type"] == "object", tool.name
        # A name the tool does not know is refused, and the schema says so.
        assert tool.input_schema["additionalProperties"] is False, tool.name
    # A client may ask before it lets a tool change something others see.
    assert {tool.name for tool in granted if not tool.annotations.read_only_hint} == {
        "replay_graph",
        "delete_mine",
        "propose_labels",
        "reply_to_conversation",
        "download_host_model",
        "write_component",
        "replay_component",
        "request_component_review",
        "save_graph",
        "start_component_graph_monitor",
        "stop_monitor",
    }
    # Deleting cannot be undone, and only what the key made can be deleted.
    assert {tool.name for tool in granted if tool.annotations.destructive_hint} == {
        "delete_mine"
    }
    # An agent reads the whole list with every session, so it stays short.
    listing = [tool.model_dump(mode="json", exclude_none=True) for tool in granted]
    assert len(json.dumps(listing)) < 40_000


def test_a_schema_says_nothing_twice():
    schema = {
        "title": "Note",
        "type": "object",
        "properties": {"title": {"title": "Title", "type": "string"}},
        "$defs": {"title": {"title": "Title", "enum": ["a"]}},
        "anyOf": [{"title": "One", "type": "null"}],
    }
    assert mcp_tools._without_titles(schema) == {
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "$defs": {"title": {"enum": ["a"]}},
        "anyOf": [{"type": "null"}],
    }


@pytest.mark.asyncio
async def test_only_the_key_of_an_agent_opens_the_door(gateway, key, stores):
    ask = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    accepts = {"Accept": "application/json, text/event-stream"}
    async with running(gateway) as client:
        nobody = await client.post(URL, json=ask, headers=accepts)
        assert nobody.status_code == 401
        assert nobody.headers["www-authenticate"] == "Bearer"
        assert nobody.json() == {"detail": "Sign in to continue"}

        other = {"Authorization": f"Bearer {new_agent_key()}"}
        revoked = await client.post(URL, json=ask, headers=accepts | other)
        assert revoked.status_code == 401
        assert revoked.json() == {"detail": "This key is not valid"}

        member = await client.post(URL, json=ask, headers=accepts | BY_MEMBER)
        assert member.status_code == 403
        assert member.json() == {"detail": "Only a key for an agent can ask this"}

        # Nothing is streamed, so there is nothing to listen to.
        listening = await client.get(URL, headers=accepts | BY_KEY)
        assert listening.status_code == 405
        assert listening.headers["allow"] == "POST"

        agent = await client.post(URL, json=ask, headers=accepts | BY_KEY)
        assert agent.status_code == 200
        assert agent.headers["content-type"].startswith("application/json")
        assert len(agent.json()["result"]["tools"]) == len(WITHOUT_THE_GRANT)
    assert stores.asked() == []


@pytest.mark.asyncio
async def test_a_reading_whose_values_could_not_be_read_says_so(gateway, key, stores):
    stores.data.device_readings.return_value = [
        {"id": key, "label": key, "broker_id": "plant", "topic": f"pump/{key}"}
        for key in ("r-quiet", "r-down")
    ]
    stores.monitors.list_radar_services.return_value = []

    def measurements(reading_id, **_):
        if reading_id == "r-down":
            raise InfrastructureError("The database did not answer")
        return [{"timestamp": SAID, "value": 1.0, "created": THEN}]

    stores.data.measurements.side_effect = measurements
    async with connected(gateway) as client:
        listed = said(await client.call_tool("list_readings", {"device_id": "pump"}))
    # One value gives no rhythm; a failed read is not mistaken for that.
    assert [item["interval_seconds"] for item in listed] == [None, None]
    assert "interval_unknown" not in listed[0]
    assert listed[1]["interval_unknown"].startswith("Its values could not be read")


@pytest.mark.asyncio
async def test_a_tool_is_a_call_to_the_api_as_the_agent(gateway, key, stores):
    device = {
        "id": "pump",
        "label": "Pump",
        "kind": "device",
        "broker_id": "plant",
        "parent_id": None,
        "reading_ids": ["r-power"],
        "online": True,
        "last_seen": THEN,
    }
    profile = {
        "reading_id": "r-power",
        "start": THEN,
        "end": THEN,
        "bucket_seconds": 60.0,
    }
    stores.data.devices.return_value = [device]
    readings = [
        {"id": key, "label": key, "broker_id": "plant", "topic": f"pump/{key}"}
        for key in ("r-power", "r-flow")
    ]
    stores.data.device_readings.return_value = readings
    stores.monitors.list_radar_services.return_value = [
        {
            "id": "service-1",
            "display_name": "Pump power",
            "stream_ids": ["r-power"],
            "status": True,
        }
    ]
    stores.data.profile.return_value = profile
    stores.data.measurements.return_value = [
        {"timestamp": f"2026-03-01T00:00:{second:02}Z", "value": 1.0, "created": THEN}
        for second in (20, 10, 0)
    ]
    async with connected(gateway) as client:
        devices = said(await client.call_tool("list_devices", {"active": True}))
        assert [item["id"] for item in devices] == ["pump"]
        # Each reading says which running monitor holds it.
        listed = said(await client.call_tool("list_readings", {"device_id": "pump"}))
        assert [item.get("held_by") for item in listed] == [
            {"id": "service-1", "name": "Pump power"},
            None,
        ]
        # And how often its values were recorded, newest first in the answer.
        assert [item["interval_seconds"] for item in listed] == [10.0, 10.0]
        looked = said(
            await client.call_tool("profile_reading", {"reading_id": "r-power"})
        )
        assert looked["bucket_seconds"] == 60

    assert stores.data.devices.await_args.kwargs == {"active": True}
    assert stores.data.device_readings.call_args.args == ("pump",)
    assert stores.data.profile.await_args.args == ("r-power",)
    assert stores.data.profile.await_args.kwargs == {"days": 14}
    assert [call[0] for call in stores.asked()] == [
        "devices",
        "device_readings",
        "measurements",
        "measurements",
        "profile",
        "list_radar_services",
    ]


@pytest.mark.asyncio
async def test_a_refusal_reaches_the_agent_in_the_words_of_the_api(
    gateway, key, stores
):
    graph_start = {
        "name": "Pump",
        "graph": {"format": "aberration.graph/1", "inputs": [], "nodes": []},
        "bindings": {"x": ["r-power"]},
    }
    refusals = (
        # The tool refuses what it does not know, without a call.
        ("drop_database", {}, "There is no tool called drop_database"),
        (
            "start_component_graph_monitor",
            graph_start,
            "This key may not start monitors",
        ),
        (
            "profile_reading",
            {"reading_id": "r-power", "nope": 3},
            "nope: Extra inputs are not permitted",
        ),
        (
            "profile_reading",
            {"reading_id": "r-power", "days": 400},
            "days: Input should be less than or equal to 90",
        ),
        ("get_monitor", {"monitor_id": "a/b"}, "'a/b' is not an id"),
    )
    async with connected(gateway) as client:
        for name, arguments, words in refusals:
            result = await client.call_tool(name, arguments)
            assert result.is_error, name
            assert words in said(result), name
    assert stores.asked() == []


def dojo_run(**fields) -> dict:
    return {
        "id": "run-1",
        "dataset_id": "d1",
        "name": "Test by an agent",
        "status": "succeeded",
        "strategy": "adaptive_stream",
        "points_total": 100,
        "points_read": 100,
        "result_count": 90,
        "alarm_count": 0,
        "error": None,
        "created_by": None,
        "created_by_agent": "Designer",
        "created_at": THEN,
        "started_at": THEN,
        "finished_at": THEN,
        "definition": {},
        "bindings": [],
        "alignment": {},
        "cancel_requested": False,
        "stats": {},
    } | fields


WHY = {
    "rationale": {
        "watches": "Pump vibration rising above its usual daily band.",
        "why": "A moving Mahalanobis distance on vibration and current.",
        "evidence": "1 alarm in 9 scored hours of the last week; no labels.",
        "limits": "First mornings alarm until it has seen a few days.",
    }
}


def monitor(**fields) -> dict:
    return {
        "id": "service-1",
        "display_name": "Pump vibration",
        "stream_ids": ["r-power"],
        "status": True,
        "shadow": True,
        "created_at": THEN,
        "operational_status": {"stage": "running"},
        "origin": {
            "author": "Designer",
            "author_kind": "agent",
            "rationale": WHY["rationale"],
            "test_run_id": "t1",
            "history": [
                {
                    "event": "started",
                    "author": "Designer",
                    "author_kind": "agent",
                    "rationale": WHY["rationale"],
                    "test_run_id": "t1",
                    "shadow": True,
                    "at": THEN,
                }
            ],
        },
    } | fields


@pytest.mark.asyncio
async def test_an_agent_finds_watches_and_stops_its_own_monitors(gateway, key, stores):
    theirs = monitor(
        id="service-2",
        stream_ids=["r-flow"],
        shadow=False,
        origin={"author": "admin@example.com", "author_kind": "member"},
    )
    stores.monitors.list_radar_services.return_value = [monitor(), theirs]
    stores.monitors.get_radar_service.return_value = monitor()
    stores.monitors.stop_monitor_as.return_value = True
    async with connected(gateway) as client:
        listed = said(await client.call_tool("list_monitors", {}))
        assert [(item["id"], item["mine"]) for item in listed] == [
            ("service-1", True),
            ("service-2", False),
        ]
        assert listed[0]["started_by"] == {"author": "Designer", "kind": "agent"}
        assert listed[1]["reading_ids"] == ["r-flow"]
        mine = said(await client.call_tool("list_monitors", {"mine": True}))
        assert [item["id"] for item in mine] == ["service-1"]

        one = said(await client.call_tool("get_monitor", {"monitor_id": "service-1"}))
        assert one["mine"] and one["shadow"]
        assert one["origin"]["rationale"] == WHY["rationale"]
        assert one["origin"]["test_run_id"] == "t1"
        assert stores.monitors.get_radar_service.await_args.args == ("service-1",)

        # Stopping is for a key that may start monitors, with a note on why.
        refused = await client.call_tool(
            "stop_monitor", {"monitor_id": "service-1", "note": "Too noisy."}
        )
        assert said(refused).startswith("This key may not start monitors")
        key.starts = "shadow"
        unexplained = await client.call_tool(
            "stop_monitor", {"monitor_id": "service-1"}
        )
        assert unexplained.is_error and "note" in said(unexplained)
        stopped = said(
            await client.call_tool(
                "stop_monitor", {"monitor_id": "service-1", "note": "Too noisy."}
            )
        )
        assert stopped == {"monitor_id": "service-1", "status": "stopped"}
    monitor_id, caller, note = stores.monitors.stop_monitor_as.await_args.args
    assert (monitor_id, caller, note) == ("service-1", key, "Too noisy.")


@pytest.mark.asyncio
async def test_an_agent_reads_what_its_key_may_do_and_the_room_to_start(
    gateway, key, stores
):
    stores.monitors.list_radar_services.return_value = [
        {"id": "m1", "status": True, "shadow": True},
        {"id": "m2", "status": True},
    ]
    async with connected(gateway) as client:
        access = said(await client.call_tool("get_access", {}))
        assert access["starts"] == "nothing"
        assert access["may"].startswith("propose")
        assert access["monitors"] == {
            "running": 2,
            "live": 1,
            "shadow": 1,
        }
        key.starts = "shadow"
        access = said(await client.call_tool("get_access", {}))
        assert "shadow" in access["may"]


@pytest.mark.asyncio
async def test_an_agent_reads_values_and_a_monitors_alarms(gateway, key, stores):
    stores.data.measurement_buckets.return_value = {
        "representation": "mean",
        "points": [
            {
                "timestamp": "2026-03-01T00:00:00Z",
                "value": 4.0,
                "minimum": 1.0,
                "maximum": 9.0,
                "count": 12,
                "start": "2026-03-01T00:00:00Z",
                "end": "2026-03-01T00:01:00Z",
            }
        ],
        "interval_ms": 60_000,
        "sample_count": 12,
    }
    evidence = [
        {
            "monitor_id": "service-1",
            "timestamp": f"2026-03-01T00:0{n}:00Z",
            "sequence_number": n,
            "reading_ids": ["r-power"],
            "input_timestamps": {},
            "strategy": "adaptive_stream",
            "anomaly_score": score,
            "threshold": 0.5,
            "alarm": True,
            "muted": True,
            "created": f"2026-03-01T00:0{n}:01Z",
        }
        for n, score in ((3, 0.7), (4, 0.9), (7, 0.6))
    ]
    stores.data.chart_evidence.return_value = evidence
    stores.monitors.get_radar_service.return_value = monitor()
    async with connected(gateway) as client:
        values = said(
            await client.call_tool(
                "get_values",
                {"reading_id": "r-power", "start": THEN, "points": 50},
            )
        )
        assert values == {
            "reading_id": "r-power",
            "columns": ["time", "mean", "min", "max", "count"],
            "rows": [["2026-03-01T00:00:00Z", 4.0, 1.0, 9.0, 12]],
            "stretch_seconds": 60.0,
        }
        [reading], window = stores.data.measurement_buckets.await_args
        assert reading == "r-power"
        # Real values only, about as many as asked for: never a mean.
        assert (window["buckets"], window["view"]) == (10, "raw")
        await client.call_tool(
            "get_values", {"reading_id": "r-power", "start": THEN, "points": 500}
        )
        assert stores.data.measurement_buckets.await_args.kwargs["buckets"] == 42

        alarms = said(
            await client.call_tool("get_monitor_alarms", {"monitor_id": "service-1"})
        )
        assert alarms["count"] == 2 and alarms["shadow"] and alarms["complete"]
        assert alarms["listed"] == [
            {
                "start": "2026-03-01T00:03:00Z",
                "end": "2026-03-01T00:04:00Z",
                "results": 2,
                "score": 0.9,
                "threshold": 0.5,
                "muted": True,
            },
            {
                "start": "2026-03-01T00:07:00Z",
                "end": "2026-03-01T00:07:00Z",
                "results": 1,
                "score": 0.6,
                "threshold": 0.5,
                "muted": True,
            },
        ]
        asked = stores.data.chart_evidence.await_args.kwargs
        assert (asked["service_id"], asked["alarm"], asked["stream_ids"]) == (
            "service-1",
            True,
            ["r-power"],
        )


@pytest.mark.asyncio
async def test_an_agent_reads_the_installations_alarms(gateway, key, stores):
    stores.alarms.query.return_value = {
        "items": [
            {
                "alarm_id": "a1",
                "timestamp": "2026-03-01T00:03:00Z",
                "device_id": "pump",
                "device_label": "Pump 2",
                "reading_ids": ["r-power"],
                "reading_labels": {"r-power": "Power"},
                "multivariate": False,
                "alarm_type": "silence",
                "value": 900.0,
                "value_type": "silence_seconds",
                "monitor_id": None,
            }
        ],
        "next": None,
        "summary": {"count": 1, "devices": 1, "latest": "2026-03-01T00:03:00Z"},
        "readings": [],
    }
    async with connected(gateway) as client:
        alarms = said(await client.call_tool("find_alarms", {"since": THEN}))
    assert alarms == {
        "count": 1,
        "devices": 1,
        "listed": [
            {
                "time": "2026-03-01T00:03:00Z",
                "device": "Pump 2",
                "readings": {"r-power": "Power"},
                "kind": "silence",
                "value": 900.0,
                "value_type": "silence_seconds",
                "monitor_id": None,
            }
        ],
        "complete": True,
    }
    [query, _] = stores.alarms.query.await_args.args
    assert (query.limit, query.reading_ids) == (50, None)


async def test_an_agent_reads_a_dataset_and_proposes_labels_for_review(
    gateway, stores, key
):
    series = {
        "id": "s1",
        "position": 0,
        "name": "motor temperature",
        "unit": "°C",
        "reading_id": None,
        "point_count": 2,
        "start_at": THEN,
        "end_at": THEN,
    }
    stores.datasets.get.return_value = {
        "id": "d1",
        "name": "Drives",
        "description": "",
        "origin": "csv",
        "source": {},
        "point_count": 2,
        "series_count": 1,
        "start_at": THEN,
        "end_at": THEN,
        "created_by": 1,
        "created_at": THEN,
        "series": [series],
    }
    label = {
        "id": "l1",
        "dataset_id": "d1",
        "start_at": THEN,
        "end_at": THEN,
        "note": "Overheated",
        "rule": "",
        "suggested_by_agent": None,
        "created_by": 1,
        "created_at": THEN,
    }
    stores.labels.list.return_value = {"items": [label]}
    pending = {
        "id": "p1",
        "dataset_id": "d1",
        "start_at": THEN,
        "end_at": THEN,
        "note": "",
        "rule": "`motor temperature` > 80",
        "created_by": None,
        "created_by_agent": "Claude",
        "created_at": THEN,
    }
    stores.pending.list.return_value = {"items": [pending]}
    stores.datasets.points.return_value = {
        "items": [{"timestamp": THEN, "value": 81.5}],
        "next_after": None,
    }
    stores.datasets.profile.return_value = {
        "series_id": "s1",
        "name": "motor temperature",
        "count": 500,
        "notes": ["It follows a cycle of 24 steps."],
    }
    stores.datasets.profile_dataset.return_value = {
        "dataset_id": "d1",
        "name": "Motor",
        "series": [{"series_id": "s1", "name": "motor temperature", "count": 500}],
    }
    made = {"items": [pending], "skipped": 0, "truncated": False, "replaced": 0}
    stores.pending.propose.return_value = made
    stores.pending.propose_by_rule.return_value = made
    async with connected(gateway) as client:
        dataset = said(await client.call_tool("get_dataset", {"dataset_id": "d1"}))
        values = said(
            await client.call_tool(
                "get_dataset_values",
                {"dataset_id": "d1", "series": "motor temperature", "limit": 5},
            )
        )
        unknown = await client.call_tool(
            "get_dataset_values", {"dataset_id": "d1", "series": "speed"}
        )
        profile = said(
            await client.call_tool(
                "profile_series", {"dataset_id": "d1", "series": "motor temperature"}
            )
        )
        whole = said(await client.call_tool("profile_series", {"dataset_id": "d1"}))
        by_rule = said(
            await client.call_tool(
                "propose_labels",
                {"dataset_id": "d1", "condition": "`motor temperature` > 80"},
            )
        )
        intervals = said(
            await client.call_tool(
                "propose_labels",
                {
                    "dataset_id": "d1",
                    "labels": [{"start_at": THEN, "end_at": LATER}],
                    "rule": "Where the motor ran hot",
                    "replace": True,
                },
            )
        )
        both = await client.call_tool(
            "propose_labels",
            {"dataset_id": "d1", "condition": "speed > 1", "labels": []},
        )
    assert [item["name"] for item in dataset["series"]] == ["motor temperature"]
    assert dataset["labels"][0]["note"] == "Overheated"
    assert dataset["pending_labels"][0]["created_by_agent"] == "Claude"
    assert values["rows"] == [[SAID, 81.5]]
    assert stores.datasets.points.await_args.args[:2] == ("d1", "s1")
    assert unknown.is_error and "motor temperature" in said(unknown)
    assert profile["count"] == 500 and profile["autocorrelation"] == []
    assert stores.datasets.profile.await_args.args == ("d1", "s1", key)
    assert whole["series"][0]["values"] is None and whole["pairs"] == []
    assert stores.datasets.profile_dataset.await_args.args == ("d1", key)
    assert by_rule == intervals
    assert [item["rule"] for item in by_rule["items"]] == ["`motor temperature` > 80"]
    assert both.is_error
    dataset_id, rule, caller = stores.pending.propose_by_rule.await_args.args
    assert (dataset_id, rule.condition, caller) == (
        "d1",
        "`motor temperature` > 80",
        key,
    )
    dataset_id, proposal, _ = stores.pending.propose.await_args.args
    assert (proposal.rule, proposal.replace, len(proposal.labels)) == (
        "Where the motor ran hot",
        True,
        1,
    )


def experiment_view(**changes) -> dict:
    return {
        "id": "ex1",
        "name": "Seeds",
        "description": "",
        "arms": 2,
        "datasets": 1,
        "runs": {"succeeded": 4},
        "complete": True,
        "created_by": None,
        "created_by_agent": "Agent",
        "created_at": THEN,
        "arm_list": [
            {"name": "a · settings.x=1", "design": "a", "settings": {"settings.x": 1}},
            {"name": "a · settings.x=2", "design": "a", "settings": {"settings.x": 2}},
        ],
        "dataset_ids": ["d1"],
        "grid": {"settings.x": [1, 2], "settings.seed": [0, 1]},
        "repeat_over": ["settings.seed"],
        "cells": [
            {
                "arm": "a · settings.x=1",
                "dataset_id": "d1",
                "repeat": {"settings.seed": 0},
                "run_id": "r1",
            },
            {
                "arm": "a · settings.x=1",
                "dataset_id": "d1",
                "repeat": {"settings.seed": 1},
                "run_id": None,
            },
        ],
    } | changes


def experiment_table(complete: bool) -> dict:
    def cell(arm: str, dataset_id: str, mean: float) -> dict:
        value = {"mean": mean, "sd": 0.1, "repeats": 2}
        return {"arm": arm, "dataset_id": dataset_id, "value": value, "pending": 0}

    arms = ["a · settings.x=1", "a · settings.x=2"]
    return {
        "experiment_id": "ex1",
        "metric": "alarm_regions.after",
        "baseline": arms[0],
        "arms": arms,
        "datasets": [{"id": "d1", "name": "Pump faults"}],
        "cells": [cell(arms[0], "d1", 0.2), cell(arms[1], "d1", 0.4)],
        "overall": [cell(arms[0], "", 0.2), cell(arms[1], "", 0.4)],
        "comparisons": [
            {
                "arm": arms[1],
                "compared": 6,
                "higher": 6,
                "lower": 0,
                "ties": 0,
                "mean_delta": 0.2,
                "p_value": 0.03125,
            }
        ],
        "complete": complete,
        "metrics": ["scores.vus_pr", "alarm_regions.after"],
    }


def experiment_front() -> dict:
    def point(arm, values, violations, rank):
        return {
            "arm": arm,
            "values": [{"mean": v, "sd": None, "repeats": 1} for v in values],
            "constraint_values": [{"mean": values[1], "sd": None, "repeats": 1}],
            "feasible": not violations,
            "violations": violations,
            "rank": rank,
            "dominated_by": [],
        }

    return {
        "experiment_id": "ex1",
        "objectives": [
            {"metric": "scores.vus_pr", "direction": "max"},
            {"metric": "false_alarms_per_day", "direction": "min"},
        ],
        "constraints": [
            {"metric": "false_alarms_per_day", "bound": "<=", "value": 1.0}
        ],
        "points": [
            point("a · settings.x=1", [0.2, 2.0], ["false_alarms_per_day<=1"], None),
            point("a · settings.x=2", [0.4, 0.5], [], 1),
        ],
        "front": ["a · settings.x=2"],
        "complete": True,
        "metrics": ["scores.vus_pr", "false_alarms_per_day"],
    }


def investigation_view(record: list[dict] | None = None) -> dict:
    record = record or []
    return {
        "id": "in1",
        "question": "Does a monitor learn a fault as normal?",
        "status": "concluded"
        if any(i["kind"] == "conclusion" for i in record)
        else "open",
        "entries": {"case": 1} if record else {},
        "created_by": None,
        "created_by_agent": "test-agent",
        "created_at": THEN,
        "updated_at": THEN,
        "context": "",
        "record": record,
    }


def entry_view(position: int, kind: str, **fields) -> dict:
    return {
        "id": f"e{position}",
        "position": position,
        "kind": kind,
        "text": "seen",
        "author": "test-agent",
        "by_agent": True,
        "created_at": THEN,
        **fields,
    }


SPREAD = {
    "id": "b1",
    "name": "Spread score",
    "description": "Scores how much the reading moves within an hour.",
    "steps": [
        {
            "component": "prepare.rolling",
            "contract_version": 1,
            "params": {"apply_to": ["value"], "statistic": "std", "window_size": 12},
            "label": "Spread",
        },
        {"component": "rule.score", "contract_version": 1, "params": {}},
    ],
    "author": "Designer",
    "author_kind": "agent",
    "run_id": "run-1",
    "evidence": "Tested in run Spread test.",
    "created_at": THEN,
}


@pytest.mark.asyncio
async def test_an_agent_answers_a_conversation_with_what_the_member_should_see(
    gateway, key, stores
):
    stores.conversations.post.return_value = (
        {
            "id": 7,
            "author": "agent",
            "author_name": "Designer",
            "parts": [{"type": "text", "text": "Here it is."}],
            "created_at": "2026-03-01T00:00:00Z",
        },
        False,
    )
    sample_graph = {
        "format": "aberration.graph/1",
        "title": "Power spike",
        "inputs": [{"id": "x"}],
        "nodes": [
            {
                "id": "rule",
                "component": "zscore-rule@0.1.0",
                "digest": "sha256:" + "0" * 64,
                "settings": {"size": 5, "threshold": 3.0},
            }
        ],
        "wires": [{"from": "x", "to": "rule.x"}],
    }
    async with connected(gateway) as client:
        answer = said(
            await client.call_tool(
                "reply_to_conversation",
                {
                    "conversation_id": "c1",
                    "text": "Here it is.",
                    "reading_ids": ["r-power"],
                    "graph": sample_graph,
                    "graph_bindings": {"x": ["r-power"]},
                    "choices": {"question": "Start it?", "options": ["Yes", "No"]},
                },
            )
        )
    assert answer["id"] == 7
    caller, conversation, message = stores.conversations.post.await_args.args
    assert caller.id == key.id and conversation == "c1"
    assert [part.type for part in message.parts] == [
        "text",
        "readings",
        "graph",
        "choices",
    ]
    assert message.parts[2].bindings == {"x": ["r-power"]}


def test_a_reply_shows_a_component_or_its_replay():
    from off_key_api_gateway.api.mcp_tools import Reply, reply_parts

    base = {"conversation_id": "c1", "text": "Built."}
    assert reply_parts(Reply(**base, component_id="sha256:a"))[-1] == {
        "type": "component",
        "component_id": "sha256:a",
    }
    assert reply_parts(Reply(**base, component_id="sha256:a", replay_id="r1"))[-1] == {
        "type": "replay",
        "component_id": "sha256:a",
        "replay_id": "r1",
    }
    with pytest.raises(ValueError, match="needs the component_id"):
        Reply(**base, replay_id="r1")


@pytest.mark.asyncio
async def test_an_agent_replays_a_component_graph_and_injects_faults(
    gateway, key, stores
):
    dataset = {
        "id": "d1",
        "name": "Copy",
        "description": "",
        "origin": "history",
        "source": {},
        "point_count": 100,
        "series_count": 1,
        "start_at": THEN,
        "end_at": LATER,
        "created_at": LATER,
        "created_by": None,
        "created_by_agent": key.name,
        "series": [
            {
                "id": "s1",
                "position": 0,
                "name": "power",
                "unit": "kW",
                "reading_id": "r-power",
                "point_count": 100,
                "start_at": THEN,
                "end_at": LATER,
            }
        ],
    }
    faulty = {**dataset, "id": "d2", "name": "Copy · 1 injected fault"}
    stores.datasets.import_history.return_value = dataset
    stores.datasets.inject_faults.return_value = faulty
    stores.components.replay_graph.return_value = {
        "ticks": 100,
        "passed": True,
        "failure": None,
        "fired_count": 2,
        "fired_per_day": 48.0,
        "fired": [
            {"time": 1000, "port": "rule.alarm", "reason": "spike", "strength": 4.2}
        ],
        "dataset_id": "d2",
        "start": THEN,
        "end": LATER,
        "seconds": 0.12,
        "label_evaluation": {
            "total_labels": 1,
            "caught": 1,
            "missed": 0,
            "false_firings": 0,
            "detection_delays_seconds": [1.0],
            "precision": 1.0,
            "recall": 1.0,
        },
    }
    graph = {
        "format": "aberration.graph/1",
        "title": "Spike detector",
        "inputs": [
            {"id": "x", "reading": {"source": "s", "entity": "e", "field": "f"}}
        ],
        "nodes": [
            {
                "id": "rule",
                "component": "zscore-rule@0.1.0",
                "digest": "sha256:" + "0" * 64,
                "settings": {},
            }
        ],
        "wires": [{"from": "x", "to": "rule.value"}],
    }
    async with connected(gateway) as client:
        result = said(
            await client.call_tool(
                "replay_graph",
                {
                    "graph": graph,
                    "bindings": {"x": ["r-power"]},
                    "days": 3,
                    "faults": [
                        {
                            "kind": "step",
                            "reading": "r-power",
                            "start": THEN,
                            "end": LATER,
                            "sigmas": 4.0,
                        }
                    ],
                },
            )
        )
    assert result["passed"] is True
    assert result["dataset_id"] == "d2"
    assert result["label_evaluation"]["recall"] == 1.0
    assert stores.datasets.import_history.await_count == 1
    assert stores.datasets.inject_faults.await_count == 1
    assert stores.components.replay_graph.await_count == 1


@pytest.mark.asyncio
async def test_an_agent_deletes_its_own_dataset(gateway, key, stores):
    async with connected(gateway) as client:
        deleted = said(await client.call_tool("delete_mine", {"dataset_id": "d1"}))
    assert deleted == {"deleted": {"dataset_id": "d1"}}
    stores.datasets.remove.assert_awaited_once()


@pytest.mark.asyncio
async def test_saved_graph_tools_and_system_health(gateway, key, stores):
    graph_doc = {
        "format": "aberration.graph/1",
        "title": "Oven guard",
        "inputs": [
            {"id": "x", "reading": {"source": "s", "entity": "e", "field": "f"}}
        ],
        "nodes": [],
        "wires": [],
    }
    stores.graphs.list_graphs.return_value = [
        {
            "id": "g1",
            "name": "Oven guard",
            "description": "",
            "version": 1,
            "node_count": 0,
            "created_at": THEN,
            "updated_at": THEN,
        }
    ]
    stores.graphs.create_graph.return_value = {
        "id": "g2",
        "name": "Pump watch",
        "description": "",
        "version": 1,
        "node_count": 0,
        "graph": graph_doc,
        "layout": {},
        "created_at": THEN,
        "updated_at": THEN,
    }
    stores.monitors.list_radar_services.return_value = [
        {
            "id": "mon-1",
            "display_name": "Oven guard",
            "shadow": True,
            "status": True,
            "stream_ids": ["oven/temp"],
            "operational_status": {"stage": "degraded", "detail": "inputs slow"},
        }
    ]
    stores.data.devices.return_value = [
        {
            "id": "oven-1",
            "label": "Oven 1",
            "kind": "oven",
            "broker_id": "plant",
            "parent_id": None,
            "online": False,
            "last_seen": None,
            "reading_ids": ["oven/temp"],
        }
    ]
    stores.alarms.query.return_value = {
        "summary": {"count": 2, "devices": 1, "latest": THEN},
        "readings": [],
        "items": [
            {
                "alarm_id": "a1",
                "timestamp": THEN,
                "device_id": "oven-1",
                "device_label": "Oven 1",
                "reading_ids": ["oven/temp"],
                "reading_labels": {"oven/temp": "Oven temp"},
                "multivariate": False,
                "alarm_type": "anomaly",
                "monitor_id": "mon-1",
                "value": 92.5,
                "value_type": "score",
            }
        ],
        "next": None,
    }
    stores.components.listed.return_value = [
        {
            "id": "sha256:abc",
            "name": "slow-drift",
            "version": 1,
            "stage": "tested",
            "title": "Slow drift",
            "role": "rule",
            "build_state": "built",
            "written_by": "agent",
            "author_name": "Claude",
            "parent_id": None,
            "wasm_digest": "sha256:wasm",
            "created_at": THEN,
        }
    ]

    async with connected(gateway) as client:
        listed = said(await client.call_tool("list_saved_graphs", {}))
        saved = said(
            await client.call_tool(
                "save_graph", {"name": "Pump watch", "graph": graph_doc}
            )
        )
        health = said(await client.call_tool("get_system_health", {"hours": 12}))

    assert listed[0]["id"] == "g1"
    assert saved["id"] == "g2"
    assert health["window_hours"] == 12
    assert health["monitors"]["shadow"] == 1
    assert health["monitors"]["unhealthy"] == [
        {
            "id": "mon-1",
            "name": "Oven guard",
            "shadow": True,
            "problem": "inputs slow",
        }
    ]
    assert health["devices"]["inactive"] == [{"id": "oven-1", "label": "Oven 1"}]
    assert health["recent_alarms"]["count"] == 2
    assert health["components_tested_not_reviewed"][0]["name"] == "slow-drift"
    assert health["saved_graphs"] == 1


@pytest.mark.asyncio
async def test_reply_to_conversation_attaches_graph_part(gateway, key, stores):
    graph_doc = {
        "format": "aberration.graph/1",
        "title": "Pump guard",
        "inputs": [
            {"id": "flow", "reading": {"source": "s", "entity": "p", "field": "f"}}
        ],
        "nodes": [{"id": "check", "component": "above-limit@1", "settings": {}}],
        "wires": [{"from": "flow", "to": "check.value"}],
    }
    stores.conversations.post.return_value = (
        {
            "id": 2,
            "author": "agent",
            "author_name": "Claude",
            "parts": [
                {"type": "text", "text": "Here is the pump guard."},
                {
                    "type": "graph",
                    "saved_graph_id": "g-pump",
                    "name": "Pump guard",
                    "graph": graph_doc,
                    "bindings": {"flow": ["pump/flow"]},
                    "replay": {"ticks": 600, "passed": True, "fired_count": 2},
                },
            ],
            "created_at": THEN,
        },
        False,
    )
    async with connected(gateway) as client:
        out = said(
            await client.call_tool(
                "reply_to_conversation",
                {
                    "conversation_id": "c1",
                    "text": "Here is the pump guard.",
                    "saved_graph_id": "g-pump",
                    "design_name": "Pump guard",
                    "graph": graph_doc,
                    "graph_bindings": {"flow": ["pump/flow"]},
                    "graph_replay": {"ticks": 600, "passed": True, "fired_count": 2},
                },
            )
        )
    assert out["id"] == 2
    sent_parts = stores.conversations.post.call_args.args[2].parts
    graph_parts = [p for p in sent_parts if p.type == "graph"]
    assert len(graph_parts) == 1
    assert graph_parts[0].saved_graph_id == "g-pump"
    assert graph_parts[0].bindings == {"flow": ["pump/flow"]}
    assert graph_parts[0].replay == {"ticks": 600, "passed": True, "fired_count": 2}


@pytest.mark.asyncio
async def test_read_library_host_models_returns_timestral(gateway, key):
    async with connected(gateway) as client:
        out = said(await client.call_tool("read_library", {"host_models": True}))
    assert out["configured"] is False
    components = {item["component"]: item for item in out["components"]}
    assert "timestral-forecaster@0.1.0" in components
    assert components["timestral-forecaster@0.1.0"]["digest"].startswith("sha256:")
    assert "window-scorer@0.1.0" in components
    assert components["window-scorer@0.1.0"]["digest"].startswith("sha256:")


@pytest.mark.asyncio
async def test_download_host_model_returns_503_when_unconfigured(gateway, key):
    async with connected(gateway) as client:
        result = await client.call_tool(
            "download_host_model", {"model": "mistralai/Timestral-5M"}
        )
    assert result.is_error
    assert "FORECAST_API_URL" in result.content[0].text


@pytest.mark.asyncio
async def test_get_monitor_alarms_includes_multivariate_attributions(
    gateway, key, stores
):
    stores.monitors.get_radar_service.return_value = monitor(
        id="mv-1",
        display_name="Oven correlation",
        reading_ids=["r-temp", "r-pressure"],
        shadow=False,
    )
    stores.data.chart_evidence.return_value = [
        {
            "monitor_id": "mv-1",
            "timestamp": "2026-03-01T00:05:00Z",
            "sequence_number": 10,
            "reading_ids": ["r-temp", "r-pressure"],
            "input_timestamps": {},
            "strategy": "component_graph",
            "anomaly_score": 11.5,
            "threshold": 4.0,
            "alarm": True,
            "muted": False,
            "created": "2026-03-01T00:05:00Z",
            "detector_results": [
                {
                    "detector_id": "ws",
                    "score": 11.5,
                    "surprise": None,
                    "attributions": [
                        {"target": "r-temp", "score": 2.3, "share": 0.2},
                        {"target": "r-pressure", "score": 9.2, "share": 0.8},
                    ],
                }
            ],
        }
    ]
    async with connected(gateway) as client:
        alarms = said(
            await client.call_tool("get_monitor_alarms", {"monitor_id": "mv-1"})
        )
    assert alarms["count"] == 1
    assert alarms["listed"][0]["attributions"] == [
        {"target": "r-pressure", "score": 9.2, "share": 0.8},
        {"target": "r-temp", "score": 2.3, "share": 0.2},
    ]
