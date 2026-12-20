"""Tests for RADAR WebAssembly component artifact materialization."""

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from off_key_core.db.base import Base
from off_key_core.db.components import LibraryComponent
from off_key_radar.component_artifacts import (
    materialize_graph_components,
    required_components,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _digest(payload: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def _graph(name: str, digest: str) -> dict:
    return {
        "format": "aberration.graph/1",
        "title": "Test graph",
        "inputs": [
            {"id": "x", "reading": {"source": "s", "entity": "e", "field": "f"}}
        ],
        "nodes": [
            {
                "id": "n1",
                "component": f"{name}@0.1.0",
                "digest": digest,
                "settings": {},
            }
        ],
        "wires": [{"from": "x", "to": "n1.x"}],
    }


class _AsyncSessionAdapter:
    def __init__(self, sync_session):
        self._sync = sync_session

    async def execute(self, stmt):
        return self._sync.execute(stmt)


def _session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[LibraryComponent.__table__])
    sync_factory = sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def factory():
        with sync_factory() as session:
            yield _AsyncSessionAdapter(session)

    return engine, sync_factory, factory


def test_required_components_rejects_traversal_and_conflicting_digests():
    good_digest = _digest(b"wasm-a")
    other_digest = _digest(b"wasm-b")
    with pytest.raises(ValueError, match="Invalid component name"):
        required_components(_graph("../evil", good_digest))
    graph = {
        "format": "aberration.graph/1",
        "nodes": [
            {"id": "a", "component": "rolling-mean@0.1.0", "digest": good_digest},
            {"id": "b", "component": "rolling-mean@0.1.0", "digest": other_digest},
        ],
    }
    with pytest.raises(ValueError, match="conflicting digests"):
        required_components(graph)


async def test_materialize_uses_fallback_dir_when_digest_matches(tmp_path: Path):
    payload = b"\x00asm\x01\x00\x00\x00"
    digest = _digest(payload)
    fallback = tmp_path / "fallback"
    fallback.mkdir()
    (fallback / "rolling-mean.wasm").write_bytes(payload)
    target = tmp_path / "target"

    await materialize_graph_components(
        _graph("rolling-mean", digest),
        target,
        fallback_dir=fallback,
    )
    assert (target / "rolling-mean.wasm").read_bytes() == payload


async def test_materialize_fetches_reviewed_wasm_from_db_and_enforces_stage(
    tmp_path: Path,
):
    payload = b"\x00asm\x01\x00\x00\x00custom"
    digest = _digest(payload)
    engine, sync_factory, factory = _session_factory()
    try:
        with sync_factory() as session:
            session.add(
                LibraryComponent(
                    id="comp-tested-1",
                    name="cusum-drift",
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
            session.commit()

        # Live monitor refuses 'tested' stage; shadow monitor allows it.
        with pytest.raises(RuntimeError, match="allowed stages"):
            await materialize_graph_components(
                _graph("cusum-drift", digest),
                tmp_path / "live-target",
                session_factory=factory,
                allow_unreviewed=False,
            )

        shadow_dir = await materialize_graph_components(
            _graph("cusum-drift", digest),
            tmp_path / "shadow-target",
            session_factory=factory,
            allow_unreviewed=True,
        )
        assert (shadow_dir / "cusum-drift.wasm").read_bytes() == payload
    finally:
        engine.dispose()


def test_radar_start_config_builds_component_graph_launch():
    from off_key_core.schemas.components import ComponentGraphExecutionConfig
    from off_key_core.schemas.pipelines import BoundInput
    from off_key_core.schemas.radar import RadarStartConfig
    from off_key_domain.services.orchestration.radar_launch import (
        build_monitor_launch,
        build_radar_workload_labels,
    )

    digest = _digest(b"wasm-live")
    graph_cfg = ComponentGraphExecutionConfig(
        graph=_graph("rolling-mean", digest),
        bindings=[
            BoundInput(
                slot_id="x",
                reading_id="reading-1",
                entity_id="oven-1",
                input_key="temperature",
                accepted_topic="telemetry/oven-1/temperature",
                value_type="number",
            )
        ],
        input_lanes={"x": ["temperature"]},
        max_stale_ms=5000,
    )
    start_cfg = RadarStartConfig(
        service_name="oven-component-monitor",
        display_name="Oven component monitor",
        topics=["telemetry/oven-1/temperature"],
        component_graph=graph_cfg,
    )
    launch = build_monitor_launch(
        service_id="mon-comp-1",
        lifecycle_version=1,
        collection_fingerprint="fp-1",
        config=start_cfg,
        validate_params=True,
    )
    assert launch.component_graph == graph_cfg
    assert launch.pipeline is None
    labels = build_radar_workload_labels(launch, "off-key-mqtt-radar:latest")
    assert labels["monitoring_strategy"] == "component_graph"
    assert labels["radar_model_type"] == "component_graph"
