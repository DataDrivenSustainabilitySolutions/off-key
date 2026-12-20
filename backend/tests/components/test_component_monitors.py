"""Tests for starting live and shadow component-graph monitors via domain & API."""

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from off_key_core.db.base import Base
from off_key_core.db.components import LibraryComponent
from off_key_core.schemas.components import ComponentGraphMonitorCreate
from off_key_domain.errors import ValidationError
from off_key_domain.services.components.monitors import start_component_graph_monitor
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _digest(payload: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def _graph(name: str, digest: str) -> dict:
    return {
        "format": "aberration.graph/1",
        "title": "Oven spike monitor",
        "inputs": [
            {
                "id": "temp",
                "reading": {
                    "source": "oven-1",
                    "entity": "sensor",
                    "field": "temperature",
                },
            }
        ],
        "nodes": [
            {
                "id": "spike",
                "component": f"{name}@0.1.0",
                "digest": digest,
                "settings": {"size": 30},
            }
        ],
        "wires": [{"from": "temp", "to": "spike.x"}],
    }


class _AsyncSessionAdapter:
    def __init__(self, sync_session):
        self._sync = sync_session

    async def execute(self, stmt):
        return self._sync.execute(stmt)


def _sqlite_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[LibraryComponent.__table__])
    sync_factory = sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def session_ctx():
        with sync_factory() as session:
            yield _AsyncSessionAdapter(session)

    return engine, sync_factory, session_ctx


def _fake_runtime():
    stream = SimpleNamespace(
        definition=SimpleNamespace(id="reading-temp-1", unit="C"),
        value_type="number",
        charger_id="oven-1",
        accepted_topic="telemetry/oven-1/temperature",
    )
    catalog = SimpleNamespace(streams=lambda selected_only=True: [stream])
    return SimpleNamespace(catalog=catalog)


async def test_start_component_graph_monitor_enforces_stage_and_starts_shadow(
    tmp_path: Path, monkeypatch
):
    payload = b"\x00asm\x01\x00\x00\x00rule"
    digest = _digest(payload)
    engine, sync_factory, session_ctx = _sqlite_session()
    monkeypatch.setattr(
        "off_key_domain.services.components.monitors.read_collection_runtime",
        AsyncMock(return_value=_fake_runtime()),
    )
    orchestrator = SimpleNamespace(
        create_radar_service=AsyncMock(
            return_value=SimpleNamespace(id="mon-cg-1", operational_stage="starting")
        )
    )
    try:
        with sync_factory() as sync_session:
            sync_session.add(
                LibraryComponent(
                    id="comp-tested-1",
                    name="zscore-rule",
                    version=1,
                    source="// rust",
                    written_by="agent",
                    author_name="bot",
                    stage="tested",
                    build_state="built",
                    wasm=payload,
                    wasm_digest=digest,
                )
            )
            sync_session.commit()

        async with session_ctx() as session:
            # Live monitor rejects 'tested' stage.
            live_req = ComponentGraphMonitorCreate(
                display_name="Oven Spike Live",
                graph=_graph("zscore-rule", digest),
                bindings={"temp": ["reading-temp-1"]},
                shadow=False,
            )
            with pytest.raises(ValidationError, match="promoted to reviewed"):
                await start_component_graph_monitor(
                    session,
                    live_req,
                    orchestrator=orchestrator,
                    fallback_dir=tmp_path,
                )

            # Shadow monitor accepts 'tested' stage and builds RadarStartConfig.
            shadow_req = ComponentGraphMonitorCreate(
                display_name="Oven Spike Shadow",
                graph=_graph("zscore-rule", digest),
                bindings={"temp": ["reading-temp-1"]},
                max_stale_ms=5000,
                shadow=True,
            )
            started = await start_component_graph_monitor(
                session,
                shadow_req,
                orchestrator=orchestrator,
                fallback_dir=tmp_path,
            )
            assert started.monitor_id == "mon-cg-1"
            assert started.shadow is True
            assert started.reading_ids == ["reading-temp-1"]
            called_cfg = orchestrator.create_radar_service.await_args.args[0]
            assert called_cfg.component_graph is not None
            assert called_cfg.component_graph.input_lanes == {"temp": ["temperature"]}
            assert called_cfg.component_graph.max_stale_ms == 5000
    finally:
        engine.dispose()


async def test_start_component_graph_monitor_rejects_mismatched_bindings(
    tmp_path: Path,
):
    digest = _digest(b"wasm")
    engine, _, session_ctx = _sqlite_session()
    try:
        async with session_ctx() as session:
            req = ComponentGraphMonitorCreate(
                display_name="Bad Bindings",
                graph=_graph("zscore-rule", digest),
                bindings={"wrong_input": ["reading-temp-1"]},
            )
            with pytest.raises(ValidationError, match="Bindings must match"):
                await start_component_graph_monitor(session, req, fallback_dir=tmp_path)
    finally:
        engine.dispose()
