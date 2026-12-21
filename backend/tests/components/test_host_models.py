"""Tests for host-backed remote model components (Timestral forecaster Phase 1)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from off_key_core.components import (
    HOST_BUILTINS,
    TIMESTRAL_NAME,
    graph_uses_remote_forecast,
    handle_host_call,
    is_host_builtin,
)
from off_key_core.schemas.pipelines import BoundInput
from off_key_core.schemas.radar_launch import ComponentGraphExecutionConfig
from off_key_core.utils.forecast_client import ForecastClient
from off_key_radar.component_artifacts import required_components
from off_key_radar.component_detector import ComponentGraphDetectionService
from off_key_radar.config.config import AnomalyDetectionConfig
from off_key_radar.result_records import _normalize_forecasts

ROOT = Path(__file__).resolve().parents[3]
HOST_BIN = ROOT / "components" / "target" / "release" / "aberration-host"


def _timestral_graph(*, context: int = 16, horizon: int = 4, stride: int = 4) -> dict:
    spec = HOST_BUILTINS[TIMESTRAL_NAME]
    return {
        "format": "aberration.graph/1",
        "title": "Timestral oven watch",
        "inputs": [
            {
                "id": "zones",
                "readings": [
                    {"source": "oven-1", "entity": "z1", "field": "temp"},
                    {"source": "oven-1", "entity": "z2", "field": "temp"},
                ],
            }
        ],
        "nodes": [
            {
                "id": "fc",
                "component": spec.component,
                "digest": spec.digest,
                "settings": {
                    "model": "mistralai/Timestral-5M",
                    "context": context,
                    "horizon": horizon,
                    "stride": stride,
                    "interval": "90%",
                },
            }
        ],
        "wires": [{"from": "zones", "to": "fc.x"}],
    }


def _fake_forecast_transport(calls: list[dict], *, status: int = 200):
    def transport(method: str, url: str, body: bytes | None, headers: dict[str, str]):
        payload = json.loads(body.decode("utf-8")) if body else {}
        calls.append({"method": method, "url": url, "payload": payload})
        if status != 200:
            return status, json.dumps(
                {"model": payload.get("model"), "status": "downloading"}
            ).encode("utf-8")
        series = payload["series"]
        horizon = payload["horizon"]
        quantiles = []
        for values in series:
            finite = [v for v in values if v is not None]
            base = finite[-1] if finite else 0.0
            # Narrow band [base - 2, base, base + 2] => half-width = 2.0.
            quantiles.append([[base - 2.0, base, base + 2.0] for _ in range(horizon)])
        response = {
            "model": payload["model"],
            "revision": "main",
            "levels": [0.05, 0.50, 0.95],
            "quantiles": quantiles,
            "elapsed_ms": 1.2,
        }
        return 200, json.dumps(response).encode("utf-8")

    return transport


def test_host_builtin_digest_matches_aberration_host_binary():
    if not HOST_BIN.is_file():
        pytest.skip("requires built components/target/release/aberration-host")
    proc = subprocess.run(
        [str(HOST_BIN), "builtins"],
        check=True,
        capture_output=True,
        text=True,
    )
    entries = json.loads(proc.stdout)
    by_name = {entry["name"]: entry for entry in entries}
    assert TIMESTRAL_NAME in by_name
    rust_entry = by_name[TIMESTRAL_NAME]
    py_spec = HOST_BUILTINS[TIMESTRAL_NAME]
    assert rust_entry["digest"] == py_spec.digest
    assert rust_entry["card"] == py_spec.card
    assert is_host_builtin(TIMESTRAL_NAME, rust_entry["digest"])
    assert not is_host_builtin(TIMESTRAL_NAME, "sha256:" + "0" * 64)


def test_required_components_validates_and_skips_host_builtins():
    graph = _timestral_graph()
    assert graph_uses_remote_forecast(graph)
    assert required_components(graph) == {}

    tampered = _timestral_graph()
    tampered["nodes"][0]["digest"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        required_components(tampered)


def test_handle_host_call_distinguishes_live_retryable_vs_replay_fatal():
    calls: list[dict] = []
    client = ForecastClient(
        "http://forecast.test",
        transport=_fake_forecast_transport(calls, status=503),
    )
    msg = {
        "call": "forecast",
        "model": "mistralai/Timestral-5M",
        "horizon": 4,
        "series": [[1.0, 2.0]],
    }
    live_reply = handle_host_call(msg, client, retryable_unavailable=True)
    assert live_reply["ok"] is False
    assert live_reply["retryable"] is True

    replay_reply = handle_host_call(msg, client, retryable_unavailable=False)
    assert replay_reply["ok"] is False
    assert replay_reply["retryable"] is False

    unconfigured = handle_host_call(msg, None, retryable_unavailable=True)
    assert unconfigured["ok"] is False
    assert unconfigured["retryable"] is False


def test_radar_detector_streams_timestral_emits_forecasts_and_checkpoints(tmp_path):
    if not HOST_BIN.is_file():
        pytest.skip("requires built components/target/release/aberration-host")
    calls: list[dict] = []
    client = ForecastClient(
        "http://forecast.test",
        transport=_fake_forecast_transport(calls, status=200),
    )
    graph = _timestral_graph(context=16, horizon=4, stride=4)
    cfg = AnomalyDetectionConfig(
        shadow=False,
        component_graph=ComponentGraphExecutionConfig(
            graph=graph,
            bindings=[
                BoundInput(
                    slot_id="zones",
                    reading_id="oven/z1",
                    entity_id="oven-1",
                    accepted_topic="telemetry/oven-1/z1",
                    input_key="oven/z1",
                ),
                BoundInput(
                    slot_id="zones",
                    reading_id="oven/z2",
                    entity_id="oven-1",
                    accepted_topic="telemetry/oven-1/z2",
                    input_key="oven/z2",
                ),
            ],
            input_lanes={"zones": ["oven/z1", "oven/z2"]},
            host_command=[str(HOST_BIN)],
            library_dir=str(tmp_path),
        ),
    )
    detector = ComponentGraphDetectionService(
        cfg,
        host_call_handler=lambda msg: handle_host_call(
            msg, client, retryable_unavailable=True
        ),
    )
    try:
        # Warm up 16 ticks (0..15): no forecast call yet.
        for i in range(16):
            res = detector.process_data_point(
                {"oven/z1": 20.0, "oven/z2": 50.0}, timestamp=1_700_000_000 + i
            )
            assert res.anomaly_score == 0.0
            assert "forecasts" not in res.context
        assert len(calls) == 0

        # Tick 16 triggers ONE batched call for both lanes; z1 jumps +6 (score 3.0).
        res = detector.process_data_point(
            {"oven/z1": 26.0, "oven/z2": 50.0}, timestamp=1_700_000_016
        )
        assert len(calls) == 1
        assert len(calls[0]["payload"]["series"]) == 2
        assert res.anomaly_score == pytest.approx(3.0)
        assert res.processed_features["fc.score"][0] == pytest.approx(3.0)
        assert res.processed_features["fc.residual"][0] == pytest.approx(6.0)
        assert res.processed_features["fc.expected"][0] == pytest.approx(20.0)
        normalized = _normalize_forecasts(res.context.get("forecasts"))
        assert len(normalized) == 2
        assert normalized[0]["detector_id"] == "fc"
        assert normalized[0]["target"] == "oven/z1"
        assert normalized[0]["slot"] == "zones"
        assert normalized[0]["expected"] == pytest.approx(20.0)
        assert normalized[0]["lower"] == pytest.approx(18.0)
        assert normalized[0]["upper"] == pytest.approx(22.0)
        issued = normalized[0].get("issued")
        assert issued is not None
        assert issued["time_basis"] == "estimated_cadence"
        assert issued["step_seconds"] == pytest.approx(1.0)
        assert issued["origin_step"] == 17
        assert [pt["lead"] for pt in issued["points"]] == [1, 2, 3]
        assert issued["points"][0]["expected"] == pytest.approx(20.0)
        assert issued["points"][0]["target_time"] is not None

        # Snapshot mid-horizon (3 cached steps left); next tick needs 0 HTTP calls.
        checkpoint = detector.export_checkpoint()
        assert checkpoint["keyframe"]["nodes"]["fc"]
        res_next = detector.process_data_point(
            {"oven/z1": 22.0, "oven/z2": 50.0}, timestamp=1_700_000_017
        )
        assert len(calls) == 1
        assert res_next.anomaly_score == pytest.approx(1.0)
        next_issued = _normalize_forecasts(res_next.context.get("forecasts"))[0][
            "issued"
        ]
        assert [pt["lead"] for pt in next_issued["points"]] == [1, 2]
    finally:
        detector.shutdown()


def test_radar_detector_tracks_waiting_for_model_on_retryable_503(tmp_path):
    if not HOST_BIN.is_file():
        pytest.skip("requires built components/target/release/aberration-host")
    calls: list[dict] = []
    ready = {"ok": False}

    def toggling_transport(
        method: str, url: str, body: bytes | None, headers: dict[str, str]
    ):
        status = 200 if ready["ok"] else 503
        return _fake_forecast_transport(calls, status=status)(
            method, url, body, headers
        )

    client = ForecastClient("http://forecast.test", transport=toggling_transport)
    graph = _timestral_graph(context=16, horizon=4, stride=4)
    cfg = AnomalyDetectionConfig(
        shadow=True,
        component_graph=ComponentGraphExecutionConfig(
            graph=graph,
            bindings=[
                BoundInput(
                    slot_id="zones",
                    reading_id="oven/z1",
                    entity_id="oven-1",
                    accepted_topic="telemetry/oven-1/z1",
                    input_key="oven/z1",
                ),
                BoundInput(
                    slot_id="zones",
                    reading_id="oven/z2",
                    entity_id="oven-1",
                    accepted_topic="telemetry/oven-1/z2",
                    input_key="oven/z2",
                ),
            ],
            input_lanes={"zones": ["oven/z1", "oven/z2"]},
            host_command=[str(HOST_BIN)],
            library_dir=str(tmp_path),
        ),
    )
    detector = ComponentGraphDetectionService(
        cfg,
        host_call_handler=lambda msg: handle_host_call(
            msg, client, retryable_unavailable=True
        ),
    )
    try:
        for i in range(16):
            detector.process_data_point(
                {"oven/z1": 20.0, "oven/z2": 50.0}, timestamp=1_700_000_000 + i
            )
        # Tick 16 hits 503 downloading -> retryable skip, waiting_for_model surfaced.
        res_wait = detector.process_data_point(
            {"oven/z1": 26.0, "oven/z2": 50.0}, timestamp=1_700_000_016
        )
        assert res_wait.context["component_graph"]["waiting_for_model"] == (
            "mistralai/Timestral-5M"
        )
        assert detector.get_model_info()["waiting_for_model"] == (
            "mistralai/Timestral-5M"
        )

        # Once weights become ready, waiting_for_model clears immediately.
        ready["ok"] = True
        res_ready = detector.process_data_point(
            {"oven/z1": 26.0, "oven/z2": 50.0}, timestamp=1_700_000_017
        )
        assert "waiting_for_model" not in res_ready.context["component_graph"]
        assert "waiting_for_model" not in detector.get_model_info()
    finally:
        detector.shutdown()


@pytest.mark.asyncio
async def test_ensure_remote_forecast_models_auto_triggers_download(monkeypatch):
    from off_key_domain.errors import ValidationError
    from off_key_domain.services.components.monitors import (
        ensure_remote_forecast_models,
    )

    downloads: list[str] = []

    def transport(method: str, url: str, body: bytes | None, headers: dict[str, str]):
        if method == "GET" and url.endswith("/v1/models"):
            return 200, json.dumps(
                {
                    "models": [
                        {
                            "id": "mistralai/Timestral-5M",
                            "family": "timestral",
                            "label": "Timestral 5M",
                            "parameters": 5_000_000,
                            "download_bytes": 21_000_000,
                            "status": "not_downloaded",
                            "max_context": 2048,
                            "max_horizon": 128,
                            "levels": [0.05, 0.5, 0.95],
                            "revision": "main",
                            "licence": "Modified MIT",
                        }
                    ]
                }
            ).encode("utf-8")
        if method == "POST" and url.endswith("/v1/downloads"):
            payload = json.loads((body or b"{}").decode("utf-8"))
            downloads.append(payload["model"])
            return 202, json.dumps(
                {
                    "id": payload["model"],
                    "family": "timestral",
                    "label": "Timestral 5M",
                    "parameters": 5_000_000,
                    "download_bytes": 21_000_000,
                    "status": "downloading",
                    "progress": 0.0,
                    "max_context": 2048,
                    "max_horizon": 128,
                    "levels": [0.05, 0.5, 0.95],
                    "revision": "main",
                    "licence": "Modified MIT",
                }
            ).encode("utf-8")
        raise AssertionError(f"Unexpected call: {method} {url}")

    monkeypatch.setattr(
        "off_key_domain.services.components.monitors.service_client",
        lambda url=None, timeout=None: ForecastClient(
            url or "http://forecast.test", transport=transport
        ),
    )
    graph = _timestral_graph()
    pending = await ensure_remote_forecast_models(
        graph, "http://forecast.test", fail_if_pending=False
    )
    assert pending == ["mistralai/Timestral-5M"]
    assert downloads == ["mistralai/Timestral-5M"]

    with pytest.raises(ValidationError, match="Downloading weights"):
        await ensure_remote_forecast_models(
            graph, "http://forecast.test", fail_if_pending=True
        )


def test_parse_inline_readings_csv_validates_columns_and_ticks():
    from off_key_domain.errors import ValidationError
    from off_key_domain.services.components.library import ComponentLibrary

    csv_text = "time,zones[0],zones[1]\n1000,20.0,50.0\n2000,21.5,\n"
    normalized, times = ComponentLibrary._parse_inline_readings_csv(
        csv_text, [("zones", 2)], max_ticks=10
    )
    assert times == [1000, 2000]
    assert normalized.startswith("time,zones[0],zones[1]\n")

    with pytest.raises(ValidationError, match="header must match"):
        ComponentLibrary._parse_inline_readings_csv(
            "time,wrong\n1000,1.0\n", [("zones", 2)], max_ticks=10
        )

    with pytest.raises(ValidationError, match="maximum is 1"):
        ComponentLibrary._parse_inline_readings_csv(
            csv_text, [("zones", 2)], max_ticks=1
        )


@pytest.mark.asyncio
async def test_record_host_calls_batches_multiple_stride_windows(tmp_path):
    if not HOST_BIN.is_file():
        pytest.skip("requires built components/target/release/aberration-host")
    calls: list[dict] = []
    client = ForecastClient(
        "http://forecast.test",
        transport=_fake_forecast_transport(calls, status=200),
    )
    graph = _timestral_graph(context=16, horizon=4, stride=4)
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    csv_lines = ["time,zones[0],zones[1]"]
    for i in range(32):
        val0 = 26.0 if i == 16 else 20.0
        csv_lines.append(f"{1_700_000_000_000 + i * 1000},{val0},50.0")
    csv_path = tmp_path / "readings.csv"
    csv_path.write_text("\n".join(csv_lines) + "\n", encoding="utf-8")

    proc = await asyncio.create_subprocess_exec(
        str(HOST_BIN),
        "record",
        str(graph_path),
        str(csv_path),
        "--library",
        str(tmp_path),
        "--host-calls",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    recorded: list[dict] = []
    while raw := await proc.stdout.readline():
        msg = json.loads(raw)
        if "call" in msg:
            reply = handle_host_call(msg, client, retryable_unavailable=False)
            proc.stdin.write((json.dumps(reply) + "\n").encode("utf-8"))
            await proc.stdin.drain()
        else:
            recorded.append(msg)
    proc.stdin.close()
    await proc.wait()
    assert proc.returncode == 0
    # 32 ticks (warmup 16, stride 4) -> 4 trigger ticks * 2 lanes = 8 windows
    # dispatched in a single batched /forecast HTTP call.
    assert len(calls) == 1
    assert len(calls[0]["payload"]["series"]) == 8
    tick_lines = [line for line in recorded if "ports" in line]
    assert len(tick_lines) == 32
    assert tick_lines[16]["ports"]["fc.score"][0] == pytest.approx(3.0)
    assert tick_lines[16]["ports"]["fc.residual"][0] == pytest.approx(6.0)
    assert tick_lines[16]["ports"]["fc.expected"][0] == pytest.approx(20.0)
    assert len(tick_lines[16]["forecasts"]) == 2
    assert len(tick_lines[16]["forecasts"][0]["future"]) == 3
