"""TDD tests for PR 3 reading-ID monitor ownership and launch provenance."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from off_key_core.db.pipeline_claims import claimed_reading_ids, first_reading_overlap
from off_key_core.schemas.radar import RadarStartConfig
from off_key_core.schemas.radar_launch import MonitorLaunch
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)
from off_key_domain.services.orchestration.radar_launch import build_monitor_launch
from off_key_domain.services.orchestration.radar_queries import service_summary


def _make_launch_config(reading_id: str, accepted_topic: str) -> dict:
    return {
        "display_name": f"Monitor {reading_id}",
        "monitoring": {"strategy": "adaptive_stream", "model_type": "iforest"},
        "pipeline": {
            "bindings": [
                {
                    "slot_id": "in_1",
                    "reading_id": reading_id,
                    "entity_id": "dev-1",
                    "accepted_topic": accepted_topic,
                    "input_key": "x",
                    "value_type": "number",
                }
            ]
        },
    }


def test_reading_id_ownership_ignores_overlapping_transport_topics():
    """Two distinct reading_ids never collide even if topic strings overlap."""
    svc_a = SimpleNamespace(
        id="svc-a",
        topics=["telemetry/site/#"],
        launch_config=_make_launch_config("reading-a", "telemetry/site/#"),
    )
    svc_b = SimpleNamespace(
        id="svc-b",
        topics=["telemetry/site/temp"],
        launch_config=_make_launch_config("reading-b", "telemetry/site/temp"),
    )

    assert claimed_reading_ids(svc_a) == ["reading-a"]
    assert claimed_reading_ids(svc_b) == ["reading-b"]
    assert (
        first_reading_overlap(claimed_reading_ids(svc_b), claimed_reading_ids(svc_a))
        is None
    )

    # Same reading_id collides even after a transport topic rename!
    svc_renamed = SimpleNamespace(
        id="svc-c",
        topics=["telemetry/other/renamed"],
        launch_config=_make_launch_config("reading-a", "telemetry/other/renamed"),
    )
    assert (
        first_reading_overlap(
            claimed_reading_ids(svc_renamed), claimed_reading_ids(svc_a)
        )
        == "reading-a"
    )


def test_service_summary_reports_bound_reading_ids_even_after_topic_remap():
    """stream_ids reports bound reading_ids rather than re-matched topics."""
    # Current catalogue remapped reading-a to a brand-new topic.
    doc = SystemDocument(
        connections=[
            SystemConnection(id="b1", label="B1", protocol="mqtt", host="b1.example")
        ],
        streams=[
            SystemStream(
                id="reading-a",
                label="Temp",
                connection_id="b1",
                topic="plant/new-topic",
                value_type="number",
            )
        ],
    )
    catalogue = SystemCollectionDefinition(document=doc, bindings=build_bindings(doc))

    svc = SimpleNamespace(
        id="svc-1",
        workload_id="wl-1",
        service_name="pipeline-svc-1",
        topics=["telemetry/b1/plant/old-topic"],
        active=True,
        desired_state="running",
        lifecycle_version=1,
        stop_requested_at=None,
        created_at=datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC),
        operational_stage="operational",
        operational_status={},
        operational_updated_at=None,
        launch_config=_make_launch_config("reading-a", "telemetry/b1/plant/old-topic"),
    )
    summary = service_summary(svc, catalogue)
    assert summary["stream_ids"] == ["reading-a"]


async def test_orchestration_assert_topics_available_uses_reading_ids():
    """Distinct readings succeed with overlapping topics; duplicate reading fails."""
    from unittest.mock import AsyncMock, patch

    import pytest
    from off_key_domain.services.orchestration.radar import RadarOrchestrationService

    existing = SimpleNamespace(
        id="svc-a",
        service_name="pipeline-svc-a",
        topics=["telemetry/site/#"],
        launch_config=_make_launch_config("reading-a", "telemetry/site/#"),
    )
    session = SimpleNamespace(bind=None)
    orchestration = RadarOrchestrationService(session)  # type: ignore[arg-type]

    with (
        patch.object(
            orchestration,
            "_reconcile_active_topic_claims",
            new=AsyncMock(return_value=[existing]),
        ),
        patch(
            "off_key_domain.services.orchestration.radar.pending_activations",
            new=AsyncMock(return_value=[]),
        ),
    ):
        # Distinct reading_id with overlapping topic string must NOT be rejected.
        await orchestration._assert_topics_available(
            topics=["telemetry/site/temp"],
            service_name="pipeline-svc-b",
            reading_ids=["reading-b"],
        )

        # Same reading_id even on a completely different topic MUST be rejected.
        with pytest.raises(ValueError, match="reading-a"):
            await orchestration._assert_topics_available(
                topics=["telemetry/renamed/path"],
                service_name="pipeline-svc-c",
                reading_ids=["reading-a"],
            )


def test_monitor_launch_preserves_catalogue_and_collection_revisions():
    """MonitorLaunch carries catalogue_revision and collection_revision provenance."""
    from tests.support.form_pipeline import minimal_component_graph

    config = RadarStartConfig(
        service_name="pipeline-svc-1",
        topics=["telemetry/entity/a"],
        component_graph=minimal_component_graph(["telemetry/entity/a"]),
        catalogue_revision=7,
        collection_revision=12,
    )
    launch = build_monitor_launch(
        service_id="svc-1",
        lifecycle_version=1,
        collection_fingerprint="fp-1",
        config=config,
        validate_params=False,
    )
    assert isinstance(launch, MonitorLaunch)
    assert launch.catalogue_revision == 7
    assert launch.collection_revision == 12


async def test_component_graph_monitor_exposes_strategy_and_configuration():
    """Component-graph monitors report their strategy and pinned graph in detail."""
    from unittest.mock import AsyncMock, patch

    from off_key_domain.services.orchestration.radar_queries import RadarServiceQueries

    graph_doc = {
        "format": "aberration.graph/1",
        "title": "Oven guard",
        "inputs": [
            {"id": "x", "reading": {"source": "s", "entity": "e", "field": "f"}}
        ],
        "nodes": [],
        "wires": [],
    }
    cg_config = {
        "graph": graph_doc,
        "bindings": [
            {
                "slot_id": "x",
                "reading_id": "oven/temp",
                "entity_id": "oven",
                "accepted_topic": "telemetry/b1/oven/temp",
                "input_key": "x",
            }
        ],
        "input_lanes": {"x": ["x"]},
        "max_stale_ms": 5000,
    }
    svc = SimpleNamespace(
        id="mon-cg-1",
        workload_id="wl-cg-1",
        service_name="cg-mon-1",
        topics=["telemetry/b1/oven/temp"],
        active=True,
        desired_state="running",
        lifecycle_version=1,
        stop_requested_at=None,
        created_at=datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC),
        operational_stage="operational",
        operational_status={},
        operational_updated_at=None,
        launch_config={
            "display_name": "Oven guard",
            "shadow": True,
            "component_graph": cg_config,
        },
    )

    summary = service_summary(svc, None)
    assert summary["monitoring_strategy"] == "component_graph"
    assert summary["model_type"] == "component_graph"
    assert summary["stream_ids"] == ["oven/temp"]

    workloads = SimpleNamespace(
        get_status_and_labels=AsyncMock(return_value=("running", {}))
    )
    queries = RadarServiceQueries(
        SimpleNamespace(bind=None),  # type: ignore[arg-type]
        workloads,  # type: ignore[arg-type]
    )
    with (
        patch(
            "off_key_domain.services.orchestration.radar_queries.find_service",
            new=AsyncMock(return_value=svc),
        ),
        patch(
            "off_key_domain.services.orchestration.radar_queries.read_collection_runtime",
            new=AsyncMock(return_value=SimpleNamespace(catalog=None)),
        ),
        patch(
            "off_key_domain.services.orchestration.radar_queries.alarm_activity",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "off_key_domain.services.orchestration.radar_queries.origins",
            new=AsyncMock(return_value={}),
        ),
    ):
        detail = await queries.get("mon-cg-1")

    assert detail is not None
    assert detail["monitoring_strategy"] == "component_graph"
    assert detail["model_type"] == "component_graph"
    assert detail["configuration"]["component_graph"] == cg_config
