"""The typed Python client agents script the API with, against the API's own routes."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest
from aberration import ApiError, Client, TimedOut
from aberration.api import Operations
from off_key_api_gateway import providers
from off_key_api_gateway.app import build_app
from off_key_api_gateway.settings import AppSettings
from off_key_core.db.base import get_db_async
from starlette.testclient import TestClient

from tests.support.gateway import AGENT_KEY, Callers, agent, member, returning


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
    http = httpx.Client(transport=Gateway(app))
    with Client("http://gateway/", AGENT_KEY, http=http) as opened:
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


class Recorded(httpx.BaseTransport):
    """Answers each request from ``answers`` by method and path, and keeps it."""

    def __init__(self, answers: dict[str, list]):
        self.answers = answers
        self.sent: list[tuple[str, str, object]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        said = json.loads(request.content) if request.content else None
        self.sent.append((request.method, request.url.path, said))
        answer = self.answers[f"{request.method} {request.url.path}"].pop(0)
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


def test_a_client_without_an_address_or_key_says_what_to_set(monkeypatch):
    monkeypatch.delenv("ABERRATION_URL", raising=False)
    monkeypatch.delenv("ABERRATION_KEY", raising=False)

    with pytest.raises(ValueError, match="ABERRATION_URL"):
        Client()
