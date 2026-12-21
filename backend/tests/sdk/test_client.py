"""The typed Python client agents script the API with, against the API's own routes."""

import inspect
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import get_type_hints
from unittest.mock import AsyncMock

import httpx
import pytest
from aberration import ApiError, Client, TimedOut
from aberration.api import (
    ExperimentView,
    Operations,
)
from off_key_api_gateway import providers
from off_key_api_gateway.app import build_app
from off_key_api_gateway.settings import AppSettings
from off_key_core.db.base import get_db_async
from starlette.testclient import TestClient

from tests.support.gateway import AGENT_KEY, Callers, agent, member, returning

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


class Gateway(httpx.BaseTransport):
    """Hands each request of the client to the gateway in this process."""

    def __init__(self, app):
        self.client = TestClient(app, base_url="http://gateway")

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        answer = self.client.request(
            request.method,
            str(request.url),
            headers=dict(request.headers),
            content=request.read(),
        )
        # The test client has already decoded the body.
        headers = {
            name: value
            for name, value in answer.headers.items()
            if name not in {"content-encoding", "content-length"}
        }
        return httpx.Response(
            answer.status_code, headers=headers, content=answer.content
        )


def gateway():
    app = build_app(AppSettings(APP_NAME="off-key-test"))
    app.dependency_overrides[get_db_async] = returning(AsyncMock())
    return app


@pytest.fixture
def data():
    return AsyncMock()


@pytest.fixture
def client(monkeypatch, data):
    Callers(monkeypatch, agent=agent(), member=member())
    app = gateway()
    app.dependency_overrides[providers.get_catalogue_data_service] = returning(data)
    with (
        httpx.Client(transport=Gateway(app)) as http,
        Client("http://gateway/", AGENT_KEY, http=http) as opened,
    ):
        yield opened


def test_a_key_reads_through_the_typed_methods(client):
    profile = client.get_agent()

    assert profile["name"] == "Designer"
    assert profile["starts"] == "nothing"


def test_a_refusal_raises_with_the_words_of_the_api(client):
    with pytest.raises(ApiError) as refused:
        client.list_members()

    assert refused.value.status == 403
    assert refused.value.operation == "GET /v1/members"
    assert isinstance(refused.value.detail, str) and refused.value.detail


def page(*stamps: str, more: bool) -> dict:
    values = [
        {"timestamp": stamp, "value": float(n), "created": stamp}
        for n, stamp in enumerate(stamps)
    ]
    cursor = {"timestamp": stamps[-1], "created": stamps[-1]} if more else None
    return {
        "data": values,
        "pagination": {"limit": 10_000, "has_more": more, "next_cursor": cursor},
    }


def test_measurements_pages_back_to_the_start_and_answers_oldest_first(client, data):
    data.measurements.side_effect = [
        page("2026-03-01T03:00:00Z", "2026-03-01T02:00:00Z", more=True),
        page("2026-03-01T01:00:00Z", "2026-02-28T23:00:00Z", more=True),
    ]

    values = client.measurements(
        "r-power",
        datetime(2026, 3, 1, tzinfo=UTC),
        datetime(2026, 3, 1, 4, tzinfo=UTC),
    )

    assert [item["timestamp"] for item in values] == [
        "2026-03-01T01:00:00Z",
        "2026-03-01T02:00:00Z",
        "2026-03-01T03:00:00Z",
    ]
    cursors = [call.kwargs["after_timestamp"] for call in data.measurements.mock_calls]
    assert cursors == [
        datetime(2026, 3, 1, 4, tzinfo=UTC),
        datetime(2026, 3, 1, 2, tzinfo=UTC),
    ]
    assert all(call.kwargs["paginated"] for call in data.measurements.mock_calls)


def test_measurements_stops_when_the_page_ends_at_start(client, data):
    data.measurements.side_effect = [
        page("2026-03-01T02:00:00Z", "2026-03-01T00:00:00Z", more=True),
    ]

    values = client.measurements(
        "r-power",
        datetime(2026, 3, 1, tzinfo=UTC),
        datetime(2026, 3, 1, 4, tzinfo=UTC),
    )

    assert [item["timestamp"] for item in values] == [
        "2026-03-01T00:00:00Z",
        "2026-03-01T02:00:00Z",
    ]
    assert data.measurements.call_count == 1


class Recorded(httpx.BaseTransport):
    """Answers each request from ``answers`` by method and path, and keeps it."""

    def __init__(self, answers: dict[str, list]):
        self.answers = answers
        self.sent: list[tuple[str, str, object]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        said = json.loads(request.content) if request.content else None
        self.sent.append((request.method, request.url.path, said))
        answer = self.answers[f"{request.method} {request.url.path}"].pop(0)
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=answer)


DATASET = {
    "id": "d1",
    "series": [
        {"id": "s1", "name": "power", "reading_id": "r-power"},
        {"id": "s2", "name": "uploaded", "reading_id": None},
    ],
}


def recorded(answers: dict[str, list]) -> tuple[Client, Recorded]:
    transport = Recorded(answers)
    return Client(
        "http://api", "offkey_x", http=httpx.Client(transport=transport), pause=0
    ), transport


def test_test_design_copies_history_and_binds_slots_to_its_series():
    client, transport = recorded(
        {
            "POST /v1/dojo/datasets/history": [DATASET],
            "POST /v1/dojo/runs": [{"id": "run-1", "status": "queued"}],
        }
    )

    run = client.test_design({"nodes": []}, {"value": "r-power"}, days=3)

    assert run["id"] == "run-1"
    [(_, _, history), (_, _, created)] = transport.sent
    assert history["reading_ids"] == ["r-power"]
    assert created == {
        "dataset_id": "d1",
        "name": "Test by an agent",
        "definition": {"nodes": []},
        "bindings": {"value": "s1"},
    }


def test_test_design_on_a_dataset_binds_by_series_name_and_refuses_unknown_ones():
    client, transport = recorded(
        {
            "GET /v1/dojo/datasets/d1": [DATASET, DATASET],
            "POST /v1/dojo/runs": [{"id": "run-2", "status": "queued"}],
        }
    )

    client.test_design({}, {"value": "uploaded"}, dataset_id="d1")
    with pytest.raises(ValueError, match="no values of r-gone"):
        client.test_design({}, {"value": "r-gone"}, dataset_id="d1")

    assert transport.sent[1][2]["bindings"] == {"value": "s2"}


def test_waiting_reads_until_the_run_ends_or_time_is_up():
    client, _ = recorded(
        {
            "GET /v1/dojo/runs/run-1": [
                {"status": "queued"},
                {"status": "running"},
                {"status": "succeeded"},
            ],
            "GET /v1/dojo/runs/run-2": [{"status": "running"}],
        }
    )

    assert client.wait_for_run("run-1")["status"] == "succeeded"
    with pytest.raises(TimedOut) as late:
        client.wait_for_run("run-2", timeout=0)
    assert late.value.last == {"status": "running"}


def test_wait_for_experiment_is_typed_and_waits_for_active_runs():
    assert get_type_hints(Client.wait_for_experiment)["return"] is ExperimentView
    client, _ = recorded(
        {
            "GET /v1/dojo/experiments/exp-1": [
                {"id": "exp-1", "runs": {"running": 1}},
                {"id": "exp-1", "runs": {"succeeded": 2}},
            ]
        }
    )

    assert client.wait_for_experiment("exp-1")["runs"] == {"succeeded": 2}


def test_redirects_and_broken_error_json_raise_api_error():
    client, _ = recorded(
        {
            "GET /v1/agents/me": [
                httpx.Response(308, headers={"location": "https://other/v1/agents/me"}),
                httpx.Response(
                    502, headers={"content-type": "application/json"}, content=b""
                ),
                httpx.Response(
                    502,
                    headers={"content-type": "application/json"},
                    content=b"<html>bad gateway</html>",
                ),
            ]
        }
    )

    with pytest.raises(ApiError) as redirected:
        client.get_agent()
    assert redirected.value.status == 308

    with pytest.raises(ApiError) as empty_json:
        client.get_agent()
    assert empty_json.value.status == 502
    assert empty_json.value.detail == ""

    with pytest.raises(ApiError) as broken_json:
        client.get_agent()
    assert broken_json.value.status == 502
    assert broken_json.value.detail == "<html>bad gateway</html>"


def test_closing_a_client_leaves_a_caller_http_client_open():
    with httpx.Client(transport=Recorded({})) as shared:
        with Client("http://api", "offkey_x", http=shared):
            pass
        assert not shared.is_closed


def test_every_operation_an_agent_scripts_is_a_method_and_no_helper_hides_one():
    document = build_app(AppSettings(APP_NAME="off-key-test")).openapi()
    offered = {
        operation["operationId"]
        for path, item in document["paths"].items()
        if path.startswith("/v1/")
        for operation in item.values()
        if "ingest" not in operation["tags"]
    }
    helpers = set(vars(Client)) - set(vars(Operations))

    assert offered <= set(vars(Operations))
    assert offered.isdisjoint(helpers)
    assert "push_ingest_batch" not in offered


def test_optional_nullable_bodies_do_not_repeat_none():
    for method in (Operations.stop_monitor, Operations.renew_live_view):
        assert "| None | None" not in str(inspect.signature(method))


def test_generator_handles_optional_body_with_required_query_and_allof():
    sys.path.insert(0, str(SCRIPTS))
    try:
        import sdk_clients
    finally:
        sys.path.remove(str(SCRIPTS))

    ts_method = sdk_clients.typescript_method(
        {
            "operationId": "update_widget",
            "method": "POST",
            "path": "/v1/widgets",
            "parameters": [
                {
                    "name": "mode",
                    "in": "query",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
            "requestBody": {
                "required": False,
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/Widget"}
                    }
                },
            },
            "responses": {"200": {}},
        }
    )
    assert "body?: Widget, query:" not in ts_method
    assert "body: Widget | undefined, query: { mode: string }" in ts_method

    assert (
        sdk_clients.python({"allOf": [{"$ref": "#/components/schemas/Widget"}]})
        == "Widget"
    )
    with pytest.raises(SystemExit):
        sdk_clients.python(
            {
                "allOf": [
                    {"$ref": "#/components/schemas/Widget"},
                    {"$ref": "#/components/schemas/Extra"},
                ]
            }
        )


def test_a_client_without_an_address_or_key_says_what_to_set(monkeypatch):
    monkeypatch.delenv("ABERRATION_URL", raising=False)
    monkeypatch.delenv("ABERRATION_KEY", raising=False)

    with pytest.raises(ValueError, match="ABERRATION_URL"):
        Client()


def test_replay_graph_posts_to_component_graph_replay():
    client, transport = recorded(
        {
            "POST /v1/components/replay-graph": [
                {"ticks": 50, "passed": True, "fired_count": 1}
            ]
        }
    )
    graph = {"format": "aberration.graph/1", "title": "T", "inputs": [], "nodes": []}
    result = client.replay_graph(
        graph, {"x": ["r-power"]}, days=5, dataset_id="d1", max_stale_ms=60_000
    )
    assert result["passed"] is True
    assert transport.sent == [
        (
            "POST",
            "/v1/components/replay-graph",
            {
                "graph": graph,
                "bindings": {"x": ["r-power"]},
                "days": 5,
                "dataset_id": "d1",
                "max_stale_ms": 60_000,
            },
        )
    ]
