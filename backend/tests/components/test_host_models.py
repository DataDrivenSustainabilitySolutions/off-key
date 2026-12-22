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
    WINDOW_SCORER_NAME,
    graph_uses_remote_forecast,
    graph_uses_remote_models,
    handle_host_call,
    is_host_builtin,
)
from off_key_core.schemas.pipelines import BoundInput
from off_key_core.schemas.radar_launch import ComponentGraphExecutionConfig
from off_key_core.utils.forecast_client import ForecastClient, InferenceRouter
from off_key_radar.component_artifacts import required_components
from off_key_radar.component_detector import ComponentGraphDetectionService
from off_key_radar.config.config import AnomalyDetectionConfig
from off_key_radar.result_records import (
    _normalize_detector_results,
    _normalize_forecasts,
)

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


def _window_scorer_graph(
    *,
    model: str = "multivariate/pca-reconstruction",
    context: int = 16,
    stride: int = 1,
) -> dict:
    spec = HOST_BUILTINS[WINDOW_SCORER_NAME]
    return {
        "format": "aberration.graph/1",
        "title": "Multivariate sensor correlation watch",
        "inputs": [
            {
                "id": "pair",
                "readings": [
                    {"source": "plant-1", "entity": "a", "field": "v"},
                    {"source": "plant-1", "entity": "b", "field": "v"},
                ],
            }
        ],
        "nodes": [
            {
                "id": "ws",
                "component": spec.component,
                "digest": spec.digest,
                "settings": {
                    "model": model,
                    "context": context,
                    "stride": stride,
                },
            }
        ],
        "wires": [{"from": "pair", "to": "ws.x"}],
    }


def _fake_forecast_transport(calls: list[dict], *, status: int = 200):
    def transport(method: str, url: str, body: bytes | None, headers: dict[str, str]):
        payload = json.loads(body.decode("utf-8")) if body else {}
        calls.append({"method": method, "url": url, "payload": payload})
        if status != 200:
            return status, json.dumps(
                {"model": payload.get("model"), "status": "downloading"}
            ).encode("utf-8")
        if url.endswith("/v1/infer"):
            windows = payload["windows"]
            scores = []
            feature_scores = []
            for win in windows:
                last = win[-1]
                a = last[0] if last and last[0] is not None else 0.0
                b = last[1] if len(last) > 1 and last[1] is not None else 0.0
                diff = abs(a - b)
                scores.append(diff)
                feature_scores.append([diff * 0.2, diff * 0.8])
            return 200, json.dumps(
                {
                    "model": payload["model"],
                    "revision": "built-in",
                    "scores": scores,
                    "feature_scores": feature_scores,
                    "elapsed_ms": 0.4,
                }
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
    for name in (TIMESTRAL_NAME, WINDOW_SCORER_NAME):
        assert name in by_name
        rust_entry = by_name[name]
        py_spec = HOST_BUILTINS[name]
        assert rust_entry["digest"] == py_spec.digest
        assert rust_entry["card"] == py_spec.card
        assert rust_entry["runtime"] == py_spec.runtime
        assert is_host_builtin(name, rust_entry["digest"])
        assert not is_host_builtin(name, "sha256:" + "0" * 64)


def test_required_components_validates_and_skips_host_builtins():
    graph = _timestral_graph()
    assert graph_uses_remote_forecast(graph)
    assert graph_uses_remote_models(graph)
    assert required_components(graph) == {}

    ws_graph = _window_scorer_graph()
    assert not graph_uses_remote_forecast(ws_graph)
    assert graph_uses_remote_models(ws_graph)
    assert required_components(ws_graph) == {}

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
async def test_ensure_remote_models_auto_triggers_download(monkeypatch):
    from off_key_domain.errors import ValidationError
    from off_key_domain.services.components.monitors import ensure_remote_models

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
        "off_key_domain.services.components.monitors.inference_router",
        lambda url=None, gpu_url=None, timeout=None: InferenceRouter(
            ForecastClient(url or "http://forecast.test", transport=transport)
        ),
    )
    graph = _timestral_graph()
    pending = await ensure_remote_models(
        graph, "http://forecast.test", fail_if_pending=False
    )
    assert pending == ["mistralai/Timestral-5M"]
    assert downloads == ["mistralai/Timestral-5M"]

    with pytest.raises(ValidationError, match="Downloading weights"):
        await ensure_remote_models(graph, "http://forecast.test", fail_if_pending=True)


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


def test_radar_detector_streams_window_scorer_and_restores_checkpoint(tmp_path):
    if not HOST_BIN.is_file():
        pytest.skip("requires built components/target/release/aberration-host")
    calls: list[dict] = []
    client = ForecastClient(
        "http://forecast.test",
        transport=_fake_forecast_transport(calls, status=200),
    )
    graph = _window_scorer_graph(context=16, stride=2)
    cfg = AnomalyDetectionConfig(
        shadow=False,
        component_graph=ComponentGraphExecutionConfig(
            graph=graph,
            bindings=[
                BoundInput(
                    slot_id="pair",
                    reading_id="plant/a",
                    entity_id="plant-1",
                    accepted_topic="telemetry/plant-1/a",
                    input_key="plant/a",
                ),
                BoundInput(
                    slot_id="pair",
                    reading_id="plant/b",
                    entity_id="plant-1",
                    accepted_topic="telemetry/plant-1/b",
                    input_key="plant/b",
                ),
            ],
            input_lanes={"pair": ["plant/a", "plant/b"]},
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
        # Warm up 15 ticks (0..14): below min_context=16, no /v1/infer calls yet.
        for i in range(15):
            res = detector.process_data_point(
                {"plant/a": 10.0 + i, "plant/b": 10.0 + i},
                timestamp=1_700_000_000 + i,
            )
            assert res.anomaly_score == 0.0
        assert len(calls) == 0

        # Tick 15 reaches context=16 and scores |a - b| == 0.0.
        res15 = detector.process_data_point(
            {"plant/a": 25.0, "plant/b": 25.0}, timestamp=1_700_000_015
        )
        assert len(calls) == 1
        assert calls[0]["url"].endswith("/v1/infer")
        assert calls[0]["payload"]["task"] == "score_window"
        assert res15.anomaly_score == pytest.approx(0.0)

        # Checkpoint and restore; tick 16 holds score (stride=2), tick 17 scores break.
        checkpoint = detector.export_checkpoint()
        assert checkpoint["keyframe"]["nodes"]["ws"]
    finally:
        detector.shutdown()

    restored = ComponentGraphDetectionService(
        cfg,
        restore_keyframe=checkpoint["keyframe"],
        host_call_handler=lambda msg: handle_host_call(
            msg, client, retryable_unavailable=True
        ),
    )
    try:
        res16 = restored.process_data_point(
            {"plant/a": 26.0, "plant/b": 26.0}, timestamp=1_700_000_016
        )
        assert len(calls) == 1
        assert res16.anomaly_score == pytest.approx(0.0)

        res17 = restored.process_data_point(
            {"plant/a": 27.0, "plant/b": 39.0}, timestamp=1_700_000_017
        )
        assert len(calls) == 2
        assert res17.anomaly_score == pytest.approx(12.0)
        assert res17.processed_features["ws.score"] == pytest.approx(12.0)
        normalized_detectors = _normalize_detector_results(
            res17.context.get("detectors")
        )
        assert len(normalized_detectors) == 1
        assert normalized_detectors[0]["detector_id"] == "ws"
        assert normalized_detectors[0]["score"] == pytest.approx(12.0)
        attrs = normalized_detectors[0]["attributions"]
        assert [(a["target"], a["share"]) for a in attrs] == [
            ("plant/b", pytest.approx(0.8)),
            ("plant/a", pytest.approx(0.2)),
        ]
    finally:
        restored.shutdown()


@pytest.mark.asyncio
async def test_record_host_calls_batches_window_scorer_windows(tmp_path):
    if not HOST_BIN.is_file():
        pytest.skip("requires built components/target/release/aberration-host")
    calls: list[dict] = []
    client = ForecastClient(
        "http://forecast.test",
        transport=_fake_forecast_transport(calls, status=200),
    )
    graph = _window_scorer_graph(context=16, stride=2)
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    csv_lines = ["time,pair[0],pair[1]"]
    for i in range(26):
        x = 10.0 + i * 0.5
        y = x + 9.0 if i == 21 else x
        csv_lines.append(f"{1_700_000_000_000 + i * 1000},{x},{y}")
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
    assert len(calls) == 1
    assert calls[0]["url"].endswith("/v1/infer")
    assert len(calls[0]["payload"]["windows"]) == 6
    tick_lines = [line for line in recorded if "ports" in line]
    assert len(tick_lines) == 26
    assert tick_lines[21]["ports"]["ws.score"] == pytest.approx(9.0)
    assert tick_lines[21]["attributions"] == [
        {
            "node": "ws",
            "score": pytest.approx(9.0),
            "feature_scores": [pytest.approx(1.8), pytest.approx(7.2)],
        }
    ]


def test_inference_router_splits_cpu_and_gpu_models():
    cpu_hits: list[str] = []
    gpu_hits: list[str] = []

    def cpu_transport(
        method: str, url: str, body: bytes | None, headers: dict[str, str]
    ):
        cpu_hits.append(f"{method} {url}")
        if url.endswith("/v1/models"):
            return 200, json.dumps(
                {
                    "models": [
                        {
                            "id": "mistralai/Timestral-5M",
                            "family": "timestral",
                            "label": "Timestral 5M",
                            "task": "forecast",
                            "device": "cpu",
                            "multivariate": False,
                            "download_bytes": 21_000_000,
                            "licence": "Modified MIT",
                            "levels": [0.05, 0.5, 0.95],
                            "max_context": 2048,
                            "max_horizon": 128,
                            "status": "ready",
                        }
                    ]
                }
            ).encode("utf-8")
        return 200, json.dumps(
            {
                "model": "mistralai/Timestral-5M",
                "revision": "main",
                "levels": [0.05, 0.5, 0.95],
                "quantiles": [[[1.0, 2.0, 3.0]]],
                "elapsed_ms": 1.0,
            }
        ).encode("utf-8")

    def gpu_transport(
        method: str, url: str, body: bytes | None, headers: dict[str, str]
    ):
        gpu_hits.append(f"{method} {url}")
        if url.endswith("/v1/models"):
            return 200, json.dumps(
                {
                    "models": [
                        {
                            "id": "gpu/outformer-base",
                            "family": "outformer",
                            "label": "Outformer Base",
                            "task": "score_window",
                            "device": "cuda",
                            "multivariate": True,
                            "download_bytes": 48_000_000,
                            "licence": "Apache-2.0",
                            "levels": [],
                            "max_context": 512,
                            "max_horizon": 1,
                            "status": "ready",
                        }
                    ]
                }
            ).encode("utf-8")
        return 200, json.dumps(
            {
                "model": "gpu/outformer-base",
                "revision": "v1",
                "scores": [4.25],
                "elapsed_ms": 2.0,
            }
        ).encode("utf-8")

    router = InferenceRouter(
        ForecastClient("http://cpu-worker:8020", transport=cpu_transport),
        gpu=ForecastClient("http://gpu-worker:8021", transport=gpu_transport),
    )
    models = {m.id: m for m in router.models()}
    assert set(models) == {"mistralai/Timestral-5M", "gpu/outformer-base"}
    assert models["gpu/outformer-base"].device == "cuda"
    assert models["gpu/outformer-base"].multivariate is True

    fc = router.forecast("mistralai/Timestral-5M", [[1.0, 2.0]], 1)
    assert fc.model == "mistralai/Timestral-5M"
    assert any(hit.endswith("/v1/forecast") for hit in cpu_hits)
    assert not any(hit.endswith("/v1/forecast") for hit in gpu_hits)

    ws = router.score_window("gpu/outformer-base", [[[1.0, 2.0], [1.0, 5.0]]])
    assert ws.scores == [4.25]
    assert any(hit.endswith("/v1/infer") for hit in gpu_hits)
    assert not any(hit.endswith("/v1/infer") for hit in cpu_hits)


def test_summarize_graph_extracts_peak_and_fired_attributions():
    from off_key_domain.services.components.replays import summarize_graph

    graph = {
        "format": "aberration.graph/1",
        "title": "Multivariate check",
        "inputs": [
            {
                "id": "sensors",
                "readings": [
                    {"source": "plant", "entity": "oven", "field": "temp"},
                    {"source": "plant", "entity": "oven", "field": "pressure"},
                ],
            }
        ],
        "nodes": [
            {"id": "ws", "component": "window-scorer@0.1.0", "settings": {}},
            {"id": "rule", "component": "threshold-rule@0.1.0", "settings": {}},
        ],
        "wires": [
            {"from": "sensors", "to": "ws.x"},
            {"from": "ws.score", "to": "rule.x"},
        ],
    }
    lines = [
        {
            "format": "aberration.recording/1",
            "graph": "sha256:abc",
            "host": "0.1.0",
            "from": 1_700_000_000_000,
            "to": 1_700_000_002_000,
            "ticks": 3,
            "every": 0,
            "ports": [
                {"id": "sensors", "type": "features"},
                {"id": "ws.score", "type": "score"},
                {"id": "rule.alarm", "type": "alarm"},
            ],
        },
        {
            "time": 1_700_000_000_000,
            "ports": {"sensors": [10.0, 20.0], "ws.score": 1.0, "rule.alarm": None},
            "attributions": [
                {"node": "ws", "score": 1.0, "feature_scores": [0.5, 0.5]}
            ],
        },
        {
            "time": 1_700_000_001_000,
            "ports": {
                "sensors": [10.0, 29.0],
                "ws.score": 9.0,
                "rule.alarm": {"reason": "joint spike", "strength": 9.0},
            },
            "attributions": [
                {"node": "ws", "score": 9.0, "feature_scores": [1.8, 7.2]}
            ],
        },
        {
            "time": 1_700_000_002_000,
            "ports": {"sensors": [15.0, 20.0], "ws.score": 12.0, "rule.alarm": None},
            "attributions": [
                {"node": "ws", "score": 12.0, "feature_scores": [9.0, 3.0]}
            ],
        },
    ]

    bound_summary = summarize_graph(
        lines,
        graph=graph,
        bindings={"sensors": ["r-temp", "r-pressure"]},
    )
    assert bound_summary["fired_count"] == 1
    assert bound_summary["fired"][0]["attributions"] == [
        {"target": "r-pressure", "score": 7.2, "share": 0.8},
        {"target": "r-temp", "score": 1.8, "share": 0.2},
    ]
    assert bound_summary["peak_attributions"] == [
        {"target": "r-temp", "score": 9.0, "share": 0.75},
        {"target": "r-pressure", "score": 3.0, "share": 0.25},
    ]

    unbound_summary = summarize_graph(lines, graph=graph)
    assert unbound_summary["peak_attributions"] == [
        {"target": "plant/oven/temp", "score": 9.0, "share": 0.75},
        {"target": "plant/oven/pressure", "score": 3.0, "share": 0.25},
    ]
