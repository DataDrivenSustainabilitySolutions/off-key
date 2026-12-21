"""Dojo routes: raw CSV uploads, bounded queries and who may change what."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from off_key_api_gateway import providers
from off_key_api_gateway.api.v1 import dojo

from tests.support.gateway import gateway_app, member, returning
from tests.support.http import asgi_client

DATASET = {
    "id": "d1",
    "name": "Trip",
    "description": "",
    "origin": "csv",
    "point_count": 1,
    "series_count": 1,
    "start_at": None,
    "end_at": None,
    "created_by": 17,
    "created_at": datetime(2026, 3, 1, tzinfo=UTC).isoformat(),
    "source": {},
    "series": [],
}


@pytest.fixture
def dojo_services():
    return SimpleNamespace(
        datasets=AsyncMock(), labels=AsyncMock(), runs=AsyncMock(), metrics=AsyncMock()
    )


@pytest.fixture
def api(dojo_services):
    def client(caller=None):
        return asgi_client(
            gateway_app(
                caller or member("admin"),
                overrides={
                    providers.get_dojo_datasets: returning(dojo_services.datasets),
                    providers.get_dojo_labels: returning(dojo_services.labels),
                },
            )
        )

    return client


def asked(dojo_services) -> list:
    return [
        call for service in vars(dojo_services).values() for call in service.mock_calls
    ]


@pytest.mark.asyncio
async def test_a_csv_upload_reaches_the_import_unchanged(api, dojo_services):
    dojo_services.datasets.import_csv.return_value = DATASET
    async with api() as client:
        response = await client.post(
            "/v1/dojo/datasets/csv",
            params={"name": "Trip", "layout": "long"},
            content=b"series,timestamp,value\na,1,2\n",
        )
    assert response.status_code == 201, response.text
    body, query = dojo_services.datasets.import_csv.await_args.args
    assert body == b"series,timestamp,value\na,1,2\n"
    assert query.model_dump(exclude_none=True) == {
        "name": "Trip",
        "description": "",
        "layout": "long",
        "series_column": "series",
        "value_column": "value",
        "hide_labels": False,
    }
    assert dojo_services.datasets.import_csv.await_args.kwargs == {
        "created_by": 17,
        "created_by_agent": None,
    }


@pytest.mark.asyncio
async def test_an_oversized_upload_is_refused_before_it_is_read(
    api, dojo_services, monkeypatch
):
    monkeypatch.setattr(dojo, "MAX_UPLOAD_BYTES", 8)
    async with api() as client:
        response = await client.post(
            "/v1/dojo/datasets/csv",
            params={"name": "Big"},
            content=b"t,a\n1,1\n2,2\n",
        )
    assert response.status_code == 413
    assert asked(dojo_services) == []


@pytest.mark.asyncio
async def test_members_without_the_dojo_are_refused(api, dojo_services):
    async with api(member("user")) as client:
        response = await client.get("/v1/dojo/datasets")
    assert response.status_code == 403
    assert asked(dojo_services) == []


@pytest.mark.asyncio
async def test_label_suggestions_take_the_gap(api, dojo_services):
    dojo_services.labels.suggestions.return_value = {"items": [], "truncated": False}
    async with api() as client:
        response = await client.get(
            "/v1/dojo/datasets/d1/label-suggestions?gap_seconds=60"
        )
        refused = await client.get(
            "/v1/dojo/datasets/d1/label-suggestions?gap_seconds=-1"
        )
    assert response.status_code == 200, response.text
    dataset_id, query, _ = dojo_services.labels.suggestions.await_args.args
    assert (dataset_id, query.gap_seconds) == ("d1", 60.0)
    assert refused.status_code == 422
    assert dojo_services.labels.suggestions.await_count == 1


@pytest.mark.asyncio
async def test_a_label_batch_is_one_write(api, dojo_services):
    dojo_services.labels.create_many.return_value = []
    label = {"start_at": "2026-03-01T00:00:00Z", "end_at": "2026-03-01T00:01:00Z"}
    async with api() as client:
        response = await client.post(
            "/v1/dojo/datasets/d1/labels/batch", json={"labels": [label] * 3}
        )
        empty = await client.post(
            "/v1/dojo/datasets/d1/labels/batch", json={"labels": []}
        )
    assert response.status_code == 201, response.text
    dataset_id, labels = dojo_services.labels.create_many.await_args.args
    assert (dataset_id, len(labels)) == ("d1", 3)
    assert dojo_services.labels.create_many.await_count == 1
    assert empty.status_code == 422
