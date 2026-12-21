"""Tests for live component-graph execution in RADAR."""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from off_key_core.schemas.pipelines import BoundInput
from off_key_core.schemas.radar_launch import (
    ComponentGraphExecutionConfig,
    MonitorLaunch,
)
from off_key_radar.component_detector import ComponentGraphDetectionService
from off_key_radar.config.config import AnomalyDetectionConfig, radar_config
from off_key_radar.detector_handle import DetectorHandle
from off_key_radar.detector_services import detector_service_class
from off_key_radar.execution_errors import FatalExecutionError
from off_key_radar.feature_validation import TelemetryFeatureValidator
from off_key_radar.memory import MemoryManager
from off_key_radar.message_processor import MessageProcessor
from off_key_radar.models import Reading
from off_key_radar.runtime_checkpoint import RuntimeCheckpoint, RuntimeCheckpointCodec

STUB_STREAM_HOST = r"""
import json, sys

restored_offset = 0
for idx, arg in enumerate(sys.argv):
    if arg == "--restore" and idx + 1 < len(sys.argv):
        with open(sys.argv[idx + 1], encoding="utf-8") as fh:
            keyframe = json.loads(fh.read().strip().splitlines()[-1])
        restored_offset = int(keyframe.get("tick", 0))

tick = restored_offset
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("command") == "quit":
        break
    if msg.get("command") == "snapshot":
        snap = {"tick": tick, "time": 1000 * tick, "readings": "", "nodes": {}}
        print(json.dumps({"snapshot": snap}), flush=True)
        continue
    vals = msg["inputs"]["temp"]
    value = vals[0]
    if value == -999.0:
        fail = {
            "node": "spike",
            "instance": 0,
            "tick": tick,
            "time": msg["time"],
            "reason": "component trapped",
        }
        print(json.dumps({"failure": fail}), flush=True)
        sys.exit(1)
    tick += 1
    fired = None
    if value is not None and value > 50.0:
        fired = {
            "reason": f"temp {value} > 50 (tick {tick})",
            "strength": float(value - 50.0),
        }
    ports = {"temp": value, "smooth.mean": value, "spike.fired": fired}
    print(json.dumps({"time": msg["time"], "ports": ports}), flush=True)
"""


def _binding() -> BoundInput:
    return BoundInput(
        slot_id="temp",
        reading_id="reading-temp-1",
        entity_id="oven-1",
        input_key="temperature",
        accepted_topic="telemetry/oven-1/temperature",
        value_type="number",
    )


def _sample_graph() -> dict:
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
                "component": "zscore-rule@0.1.0",
                "digest": "sha256:0000",
                "settings": {"size": 30},
            }
        ],
        "wires": [{"from": "temp", "to": "spike.x"}],
    }


def _config(tmp_path: Path, *, shadow: bool = False) -> AnomalyDetectionConfig:
    script = tmp_path / "stub_host.py"
    script.write_text(STUB_STREAM_HOST, encoding="utf-8")
    graph_cfg = ComponentGraphExecutionConfig(
        graph=_sample_graph(),
        bindings=[_binding()],
        input_lanes={"temp": ["temperature"]},
        max_stale_ms=5000,
        host_command=[sys.executable, str(script)],
        library_dir=str(tmp_path),
    )
    launch = MonitorLaunch(
        service_id="mon-component-1",
        lifecycle_version=1,
        component_graph=graph_cfg,
        shadow=shadow,
        log_max_lateness_seconds=60,
    )
    cfg = radar_config(launch)
    assert cfg.subscription_topics == ["telemetry/oven-1/temperature"]
    assert cfg.model_label == "component_graph"
    assert detector_service_class(cfg) is ComponentGraphDetectionService
    return cfg


def test_component_graph_detector_scores_fires_and_checkpoints(tmp_path: Path):
    cfg = _config(tmp_path)
    codec = RuntimeCheckpointCodec("mon-component-1", cfg, b"test-secret")
    service = ComponentGraphDetectionService(cfg)
    try:
        normal = service.process_data_point(
            {"temperature": 22.5},
            topic="telemetry/oven-1/temperature",
            charger_id="oven-1",
            timestamp=1766000001.0,
        )
        assert not normal.is_anomaly
        assert normal.should_persist
        assert normal.severity == "normal"

        spike = service.process_data_point(
            {"temperature": 65.0},
            topic="telemetry/oven-1/temperature",
            charger_id="oven-1",
            timestamp=1766000002.0,
        )
        assert spike.is_anomaly
        assert spike.anomaly_score == 15.0
        assert spike.severity == "high"
        assert spike.model_info["fired"][0]["port"] == "spike.fired"

        encoded = codec.encode(
            RuntimeCheckpoint(
                detector=service.export_checkpoint(),
                log_position=42,
            )
        )
    finally:
        service.shutdown()

    decoded = codec.decode(encoded)
    restored = ComponentGraphDetectionService.from_checkpoint_data(
        decoded.detector, cfg
    )
    try:
        assert restored.processed_count == 2
        assert restored.anomaly_count == 1
        after = restored.process_data_point(
            {"temperature": 55.0},
            topic="telemetry/oven-1/temperature",
            charger_id="oven-1",
            timestamp=1766000003.0,
        )
        assert after.is_anomaly
        assert "tick 3" in after.model_info["fired"][0]["reason"]
        assert restored.processed_count == 3
    finally:
        restored.shutdown()


def test_component_graph_detector_shadow_and_fatal_error(tmp_path: Path):
    cfg = _config(tmp_path, shadow=True)
    service = ComponentGraphDetectionService(cfg)
    try:
        shadow_spike = service.process_data_point(
            {"temperature": 65.0},
            timestamp=1766000001.0,
        )
        assert not shadow_spike.is_anomaly
        assert shadow_spike.model_info["shadow"] is True
        assert shadow_spike.model_info["fired"]

        with pytest.raises(FatalExecutionError, match="component trapped"):
            service.process_data_point({"temperature": -999.0}, timestamp=1766000002.0)
    finally:
        service.shutdown()


def test_component_graph_runs_through_message_processor(tmp_path: Path):
    cfg = _config(tmp_path)
    service = ComponentGraphDetectionService(cfg)
    handle = DetectorHandle(service)
    processor = MessageProcessor(
        detector=handle,
        feature_validator=TelemetryFeatureValidator(),
        memory_manager=MemoryManager(max_memory_mb=512),
        inputs=cfg.bindings,
        timing=cfg.timing(),
        held=cfg.held_seconds,
    )
    try:
        now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
        reading = Reading(
            reading_id="reading-temp-1",
            value=70.0,
            received_at=now,
            received_monotonic=1.0,
            event_at=now,
        )
        result = processor.process(reading)
        assert result is not None
        assert result.is_anomaly
        assert result.anomaly_score == 20.0
    finally:
        service.shutdown()


@pytest.mark.asyncio
async def test_component_graph_detector_starts_inside_running_event_loop(
    tmp_path: Path,
):
    """RadarService._setup_anomaly_detection runs inside an active asyncio loop."""
    cfg = _config(tmp_path)
    service = ComponentGraphDetectionService(cfg)
    try:
        result = service.process_data_point(
            {"temperature": 75.0}, timestamp=1766000001.0
        )
        assert result.is_anomaly
        assert result.anomaly_score == 25.0
    finally:
        service.shutdown()


def test_component_graph_result_projects_to_evidence_and_anomalies(tmp_path: Path):
    from off_key_radar.result_records import ResultProjector

    projector = ResultProjector("graph-monitor-1")
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)

    live_service = ComponentGraphDetectionService(_config(tmp_path, shadow=False))
    try:
        normal = live_service.process_data_point(
            {"temperature": 25.0}, timestamp=now.timestamp()
        )
        normal.readings = {"reading-temp-1": now}
        prepared_normal = projector.prepare(normal)
        assert len(prepared_normal.evidence) == 1
        assert prepared_normal.evidence[0]["strategy"] == "component_graph"
        assert prepared_normal.evidence[0]["sequence_number"] == 1
        assert prepared_normal.evidence[0]["alarm"] is False
        assert prepared_normal.anomalies == []

        spike = live_service.process_data_point(
            {"temperature": 75.0}, timestamp=now.timestamp() + 1.0
        )
        spike.readings = {"reading-temp-1": now}
        prepared_spike = projector.prepare(spike)
        assert len(prepared_spike.evidence) == 1
        assert prepared_spike.evidence[0]["strategy"] == "component_graph"
        assert prepared_spike.evidence[0]["alarm"] is True
        assert prepared_spike.evidence[0]["muted"] is False
        assert len(prepared_spike.anomalies) == 1
        assert prepared_spike.anomalies[0]["anomaly_type"] == "component_graph"
        assert prepared_spike.anomalies[0]["value_type"] == "anomaly_score"
    finally:
        live_service.shutdown()

    shadow_service = ComponentGraphDetectionService(_config(tmp_path, shadow=True))
    try:
        shadow_spike = shadow_service.process_data_point(
            {"temperature": 75.0}, timestamp=now.timestamp() + 2.0
        )
        shadow_spike.readings = {"reading-temp-1": now}
        prepared_shadow = projector.prepare(shadow_spike)
        assert len(prepared_shadow.evidence) == 1
        assert prepared_shadow.evidence[0]["alarm"] is False
        assert prepared_shadow.evidence[0]["muted"] is True
        assert prepared_shadow.anomalies == []
    finally:
        shadow_service.shutdown()


def test_extract_events_ignores_wired_intermediate_events_and_preserves_alarm_window():
    from off_key_radar.component_detector import (
        _extract_events,
        _extract_score,
        _wired_sources,
    )

    graph = {
        "format": "aberration.graph/1",
        "nodes": [
            {"id": "smooth", "component": "rolling-mean@0.1.0", "digest": "sha256:00"},
            {"id": "rule", "component": "zscore-rule@0.1.0", "digest": "sha256:01"},
            {"id": "debounce", "component": "debounce@0.1.0", "digest": "sha256:02"},
        ],
        "wires": [
            {"from": "temp", "to": "smooth.x"},
            {"from": "smooth.mean", "to": "rule.x"},
            {"from": "rule.fired", "to": "debounce.in"},
        ],
    }
    wired = _wired_sources(graph)

    # Intermediate rule.fired is suppressed by debounce.alarm=None: no alarm,
    # and smooth.mean (42.5 C) must not leak into anomaly_score.
    suppressed_ports = {
        "temp": 42.5,
        "smooth.mean": 42.5,
        "rule.fired": {"reason": "transient spike", "strength": 6.0},
        "debounce.alarm": None,
    }
    suppressed_events = _extract_events(suppressed_ports, wired_sources=wired)
    assert suppressed_events == []
    assert (
        _extract_score(suppressed_ports, suppressed_events, wired_sources=wired) == 0.0
    )

    # Terminal Alarm carries evidence_from/evidence_to and negative strength magnitude.
    alarm_ports = {
        "temp": 5.0,
        "smooth.mean": 5.0,
        "rule.fired": {"reason": "drop", "strength": -15.0},
        "debounce.alarm": {
            "reason": "sustained drop",
            "strength": -15.0,
            "evidence_from": 1766000000000,
            "evidence_to": 1766000005000,
        },
    }
    alarm_events = _extract_events(alarm_ports, wired_sources=wired)
    assert len(alarm_events) == 1
    assert alarm_events[0]["port"] == "debounce.alarm"
    assert alarm_events[0]["evidence_from"] == 1766000000000
    assert alarm_events[0]["evidence_to"] == 1766000005000
    assert _extract_score(alarm_ports, alarm_events, wired_sources=wired) == 15.0
