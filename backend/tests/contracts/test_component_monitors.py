"""Tests for starting live and shadow component-graph monitors via domain & API."""

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from off_key_core.db.base import Base
from off_key_core.db.components import ComponentPromotion, LibraryComponent
from off_key_core.db.models import Agent, MonitorEventRecord
from off_key_core.schemas.components import ComponentGraphMonitorCreate
from off_key_domain.errors import ValidationError
from off_key_domain.services.components.monitors import start_component_graph_monitor
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from tests.contracts.composer import RELEASE_LIBRARY, composer_digest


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
        self.added: list[object] = []

    def add(self, obj):
        self.added.append(obj)
        if isinstance(obj, MonitorEventRecord) and obj.id is None:
            obj.id = len(self.added)
        self._sync.add(obj)

    async def execute(self, stmt):
        return self._sync.execute(stmt)

    async def scalar(self, stmt):
        return self._sync.scalar(stmt)

    async def commit(self):
        self._sync.commit()


def _sqlite_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            LibraryComponent.__table__,
            ComponentPromotion.__table__,
            MonitorEventRecord.__table__,
        ],
    )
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


@pytest.mark.parametrize("name", ["zscore-rule", "rolling-mean"])
async def test_composer_builtin_starts_in_shadow_with_an_empty_library(
    monkeypatch, name
):
    request = ComponentGraphMonitorCreate(
        display_name="Browser check",
        graph=_graph(name, composer_digest(f"{name}@0.1.0")),
        bindings={"temp": ["reading-temp-1"]},
        shadow=True,
    )
    monkeypatch.setattr(
        "off_key_domain.services.components.monitors.read_collection_runtime",
        AsyncMock(return_value=_fake_runtime()),
    )
    start = AsyncMock(
        return_value=SimpleNamespace(id="mon-cg-1", operational_stage="starting")
    )
    engine, _, session_ctx = _sqlite_session()
    try:
        async with session_ctx() as session:
            started = await start_component_graph_monitor(
                session,
                request,
                orchestrator=SimpleNamespace(create_radar_service=start),
                fallback_dir=RELEASE_LIBRARY,
            )
            assert started.shadow
            assert start.await_args.args[0].component_graph.graph == request.graph
    finally:
        engine.dispose()


@pytest.mark.parametrize("name", ["zscore-rule", "cusum-drift", "mad-score"])
async def test_browser_examples_and_unknown_builds_still_require_promotion(
    name, tmp_path, monkeypatch
):
    if name == "zscore-rule":
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("COMPONENT_LIBRARY_DIR", raising=False)
        draft = tmp_path / "components/dist/zscore-rule.wasm"
        draft.parent.mkdir(parents=True)
        draft.write_bytes(b"unrecognized build")
        digest = _digest(b"unrecognized build")
        fallback = None
    else:
        digest = composer_digest(f"{name}@0.1.0")
        fallback = RELEASE_LIBRARY
    request = ComponentGraphMonitorCreate(
        display_name="Unapproved build",
        graph=_graph(name, digest),
        bindings={"temp": ["reading-temp-1"]},
        shadow=True,
    )
    engine, _, session_ctx = _sqlite_session()
    try:
        async with session_ctx() as session:
            with pytest.raises(ValidationError, match="promoted to tested"):
                await start_component_graph_monitor(
                    session, request, fallback_dir=fallback
                )
    finally:
        engine.dispose()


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


async def test_live_monitor_rejects_shadow_only_review_and_accepts_live_review(
    tmp_path: Path, monkeypatch
):
    shadow_payload = b"\x00asm\x01\x00\x00\x00rule-shadow"
    shadow_digest = _digest(shadow_payload)
    live_payload = b"\x00asm\x01\x00\x00\x00rule-live"
    live_digest = _digest(live_payload)
    engine, sync_factory, session_ctx = _sqlite_session()
    monkeypatch.setattr(
        "off_key_domain.services.components.monitors.read_collection_runtime",
        AsyncMock(return_value=_fake_runtime()),
    )
    orchestrator = SimpleNamespace(
        create_radar_service=AsyncMock(
            return_value=SimpleNamespace(id="mon-cg-live", operational_stage="starting")
        )
    )
    try:
        with sync_factory() as sync_session:
            sync_session.add_all(
                [
                    LibraryComponent(
                        id="comp-shadow-reviewed",
                        name="zscore-rule",
                        version=1,
                        source="// rust shadow",
                        written_by="agent",
                        author_name="bot",
                        stage="reviewed",
                        build_state="built",
                        wasm=shadow_payload,
                        wasm_digest=shadow_digest,
                    ),
                    ComponentPromotion(
                        id=1,
                        component_id="comp-shadow-reviewed",
                        from_stage="tested",
                        to_stage="reviewed",
                        target="shadow",
                        level="automatic",
                        state="approved",
                        requested_by="bot",
                        decided_by="policy: automatic",
                    ),
                    LibraryComponent(
                        id="comp-live-reviewed",
                        name="zscore-rule",
                        version=2,
                        source="// rust live",
                        written_by="agent",
                        author_name="bot",
                        stage="reviewed",
                        build_state="built",
                        wasm=live_payload,
                        wasm_digest=live_digest,
                    ),
                    ComponentPromotion(
                        id=2,
                        component_id="comp-live-reviewed",
                        from_stage="tested",
                        to_stage="reviewed",
                        target="live",
                        level="ask",
                        state="approved",
                        requested_by="bot",
                        decided_by="alice@example.com",
                    ),
                ]
            )
            sync_session.commit()

        async with session_ctx() as session:
            shadow_only_req = ComponentGraphMonitorCreate(
                display_name="Oven Spike Live",
                graph=_graph("zscore-rule", shadow_digest),
                bindings={"temp": ["reading-temp-1"]},
                shadow=False,
            )
            with pytest.raises(ValidationError, match="reviewed for live"):
                await start_component_graph_monitor(
                    session,
                    shadow_only_req,
                    orchestrator=orchestrator,
                    fallback_dir=tmp_path,
                )

            live_req = ComponentGraphMonitorCreate(
                display_name="Oven Spike Live",
                graph=_graph("zscore-rule", live_digest),
                bindings={"temp": ["reading-temp-1"]},
                shadow=False,
            )
            started = await start_component_graph_monitor(
                session,
                live_req,
                orchestrator=orchestrator,
                fallback_dir=tmp_path,
            )
            assert started.monitor_id == "mon-cg-live"
            assert started.shadow is False
    finally:
        engine.dispose()


async def test_start_component_graph_monitor_records_caller_history(
    tmp_path: Path, monkeypatch
):
    payload = b"\x00asm\x01\x00\x00\x00hist"
    digest = _digest(payload)
    engine, sync_factory, session_ctx = _sqlite_session()
    monkeypatch.setattr(
        "off_key_domain.services.components.monitors.read_collection_runtime",
        AsyncMock(return_value=_fake_runtime()),
    )
    orchestrator = SimpleNamespace(
        create_radar_service=AsyncMock(
            return_value=SimpleNamespace(id="mon-cg-hist", operational_stage="starting")
        )
    )
    caller = Agent(id=7, name="Designer", key_hash="h", starts="shadow")
    try:
        with sync_factory() as sync_session:
            sync_session.add(
                LibraryComponent(
                    id="comp-hist-1",
                    name="zscore-rule",
                    version=1,
                    source="// rust",
                    written_by="agent",
                    author_name="Designer",
                    stage="tested",
                    build_state="built",
                    wasm=payload,
                    wasm_digest=digest,
                )
            )
            sync_session.commit()

        async with session_ctx() as session:
            req = ComponentGraphMonitorCreate(
                display_name="Oven Spike Shadow",
                graph=_graph("zscore-rule", digest),
                bindings={"temp": ["reading-temp-1"]},
                shadow=True,
            )
            await start_component_graph_monitor(
                session,
                req,
                caller=caller,
                orchestrator=orchestrator,
                fallback_dir=tmp_path,
            )

        with sync_factory() as sync_session:
            rows = list(sync_session.scalars(select(MonitorEventRecord)))
            assert len(rows) == 1
            assert rows[0].service_id == "mon-cg-hist"
            assert rows[0].event == "started"
            assert rows[0].author == "Designer"
            assert rows[0].author_kind == "agent"
            assert rows[0].agent_id == 7
            assert rows[0].shadow is True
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
