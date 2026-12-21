"""Guardrails ensuring pre-1.0 shims and retired migration paths stay removed."""

from pathlib import Path

from off_key_core.db.migrate import BASELINE, migration_files
from off_key_core.db.models import CollectionState, PipelineActivation, Telemetry
from off_key_core.schemas import radar as radar_schemas

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_v1_starts_from_clean_baseline():
    files = list(migration_files())
    assert files and files[0] == BASELINE


def test_removed_pre_1_0_shims_stay_gone():
    assert not hasattr(radar_schemas, "FormMonitorConfig")
    assert not hasattr(radar_schemas, "AdaptiveStreamConfig")
    assert not hasattr(radar_schemas, "StaticBaselineConfig")
    assert not Telemetry.__table__.c["received_at"].nullable
    assert not CollectionState.__table__.c["event_time"].nullable
    assert "claim_reading_ids" in PipelineActivation.__table__.c
    assert "claim_topics" not in PipelineActivation.__table__.c

    for compose_file in (
        REPO_ROOT / "compose.appliance.yml",
        REPO_ROOT / "docker-compose.yml",
        REPO_ROOT / "infra/stack/docker-compose.swarm.yml",
    ):
        assert "api-gateway" not in compose_file.read_text(), compose_file
        assert "TACTIC_RADAR_DEFAULT_MQTT_" not in compose_file.read_text(), (
            compose_file
        )
