"""Tests for the server-side saved component-graph library and gateway CRUD routes."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import pytest
from off_key_api_gateway import providers
from off_key_api_gateway.app import build_app
from off_key_api_gateway.settings import AppSettings
from off_key_core.db.base import Base, get_db_async
from off_key_core.db.models import MonitoringPipeline
from off_key_core.schemas.components import SavedGraphCreate, SavedGraphUpdate
from off_key_domain.errors import NotFoundError, ValidationError
from off_key_domain.services.components.graphs import SavedGraphLibrary
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.support.gateway import BY_KEY, BY_MEMBER, Callers, agent, member, returning

SAMPLE_GRAPH = {
    "format": "aberration.graph/1",
    "title": "Oven drift",
    "inputs": [
        {"id": "temp", "reading": {"source": "mqtt", "entity": "oven", "field": "c"}}
    ],
    "nodes": [
        {
            "id": "rule",
            "component": "zscore-rule@0.1.0",
            "digest": "sha256:" + "a" * 64,
            "settings": {},
        }
    ],
    "wires": [{"from": "temp", "to": "rule.value"}],
}


class _AsyncSessionAdapter:
    def __init__(self, sync_session):
        self._sync = sync_session

    async def execute(self, stmt):
        return self._sync.execute(stmt)

    async def get(self, entity, ident):
        return self._sync.get(entity, ident)

    def add(self, instance):
        self._sync.add(instance)

    async def flush(self):
        self._sync.flush()

    async def delete(self, instance):
        self._sync.delete(instance)

    async def commit(self):
        self._sync.commit()


def _sqlite_sessions():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[MonitoringPipeline.__table__])
    sync_factory = sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def session_ctx():
        with sync_factory() as session:
            yield _AsyncSessionAdapter(session)

    return engine, session_ctx


@pytest.mark.asyncio
async def test_saved_graph_library_crud_and_validation():
    engine, sessions = _sqlite_sessions()
    try:
        async with sessions() as session:
            lib = SavedGraphLibrary(session)
            assert await lib.list_graphs() == []

            with pytest.raises(ValidationError):
                await lib.create_graph(
                    SavedGraphCreate(name="Bad", graph={"format": "wrong/1"})
                )

            created = await lib.create_graph(
                SavedGraphCreate(
                    name="Oven drift",
                    description="Watches oven temperature",
                    graph=SAMPLE_GRAPH,
                    layout={"temp": {"x": 10, "y": 20}},
                )
            )
            assert created.version == 1
            assert created.node_count == 1
            assert created.layout == {"temp": {"x": 10, "y": 20}}

            listed = await lib.list_graphs()
            assert [item.id for item in listed] == [created.id]

            updated = await lib.update_graph(
                created.id,
                SavedGraphUpdate(
                    name="Oven drift v2", layout={"temp": {"x": 50, "y": 80}}
                ),
            )
            assert updated.version == 2
            assert updated.name == "Oven drift v2"
            assert updated.layout == {"temp": {"x": 50, "y": 80}}

            await lib.delete_graph(created.id)
            assert await lib.list_graphs() == []
            with pytest.raises(NotFoundError):
                await lib.get_graph(created.id)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_saved_graph_routes_allow_agents_to_save_and_members_to_delete(
    monkeypatch,
):
    Callers(monkeypatch, agent=agent(), member=member("admin"))
    engine, sessions = _sqlite_sessions()

    app = build_app(AppSettings(APP_NAME="off-key-test"))

    async def provide_graphs():
        async with sessions() as session:
            yield SavedGraphLibrary(session)
            await session.commit()

    app.dependency_overrides[get_db_async] = returning(AsyncMock())
    app.dependency_overrides[providers.get_saved_graph_library] = provide_graphs

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            created = await client.post(
                "/v1/components/graphs",
                headers=BY_KEY,
                json={"name": "Agent graph", "graph": SAMPLE_GRAPH},
            )
            assert created.status_code == 201, created.text
            graph_id = created.json()["id"]

            listed = await client.get(
                "/v1/components/graphs",
                headers=BY_KEY,
            )
            assert listed.status_code == 200
            assert [item["id"] for item in listed.json()] == [graph_id]

            # Agents cannot delete saved workspace graphs; members can.
            refused = await client.delete(
                f"/v1/components/graphs/{graph_id}",
                headers=BY_KEY,
            )
            assert refused.status_code == 403

            deleted = await client.delete(
                f"/v1/components/graphs/{graph_id}",
                headers=BY_MEMBER,
            )
            assert deleted.status_code == 204
    finally:
        engine.dispose()
