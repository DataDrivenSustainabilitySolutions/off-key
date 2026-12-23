"""Live RADAR detector backed by a pinned WebAssembly component graph."""

import asyncio
import json
import math
import os
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, TypeVar

from off_key_core.components import graph_uses_remote_models, handle_host_call
from off_key_core.config.components import get_component_settings
from off_key_core.schemas.radar_launch import ComponentGraphExecutionConfig
from off_key_core.utils.forecast_client import (
    ForecastClientSettings,
    inference_router,
)

from .component_runner import ComponentGraphRunner, ComponentStepError
from .config.config import AnomalyDetectionConfig
from .execution_errors import FatalExecutionError
from .models import AnomalyResult

DEFAULT_HOST_BINARY = "aberration-host"
_T = TypeVar("_T")


class _AsyncLoopThread:
    """Dedicated background event loop driving ComponentGraphRunner safely."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever,
            name="radar-component-graph-loop",
            daemon=True,
        )
        self._thread.start()

    def run(self, coro: Coroutine[Any, Any, _T]) -> _T:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    def close(self) -> None:
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)
        if not self._loop.is_closed():
            self._loop.close()


def _wired_sources(graph: dict[str, Any]) -> frozenset[str]:
    wires = graph.get("wires")
    if not isinstance(wires, list):
        return frozenset()
    return frozenset(
        wire["from"]
        for wire in wires
        if isinstance(wire, dict) and isinstance(wire.get("from"), str)
    )


def _node_input_sources(
    graph: dict[str, Any], input_lanes: Mapping[str, list[str]]
) -> dict[str, tuple[str | None, list[str]]]:
    """Trace each node's upstream input id and bound reading keys."""
    wires = graph.get("wires")
    if not isinstance(wires, list):
        return {}
    parent_of: dict[str, str] = {}
    for wire in wires:
        if not isinstance(wire, dict):
            continue
        src = wire.get("from")
        dst = wire.get("to")
        if isinstance(src, str) and isinstance(dst, str):
            dst_node = dst.split(".", 1)[0]
            src_node = src.split(".", 1)[0]
            parent_of.setdefault(dst_node, src_node)
    resolved: dict[str, tuple[str | None, list[str]]] = {}
    for node in parent_of:
        cur = node
        seen: set[str] = set()
        while cur in parent_of and cur not in seen:
            seen.add(cur)
            cur = parent_of[cur]
        if cur in input_lanes:
            resolved[node] = (cur, list(input_lanes[cur]))
    return resolved


def _build_issued_forecast(
    future: Any,
    *,
    event_time: datetime | None,
    origin_step: int,
    step_seconds: float | None,
) -> dict[str, Any] | None:
    if not isinstance(future, list) or not future or event_time is None:
        return None
    points: list[dict[str, Any]] = []
    for item in future[:64]:
        if not isinstance(item, dict):
            continue
        lead = item.get("lead")
        expected = item.get("expected")
        if (
            isinstance(lead, bool)
            or not isinstance(lead, int)
            or lead < 1
            or isinstance(expected, bool)
            or not isinstance(expected, int | float)
            or not math.isfinite(float(expected))
        ):
            continue
        target_time = (
            (event_time + timedelta(seconds=step_seconds * lead)).isoformat()
            if step_seconds is not None
            else None
        )
        points.append(
            {
                "lead": lead,
                "target_step": origin_step + lead,
                "target_time": target_time,
                "expected": float(expected),
                "lower": item.get("lower"),
                "upper": item.get("upper"),
            }
        )
    if not points:
        return None
    return {
        "issued_at": event_time.isoformat(),
        "origin_step": origin_step,
        "origin_time": event_time.isoformat(),
        "time_basis": "estimated_cadence"
        if step_seconds is not None
        else "unavailable",
        "step_seconds": step_seconds,
        "points": points,
    }


def _extract_forecasts(
    raw: Any,
    node_inputs: Mapping[str, tuple[str | None, list[str]]],
    *,
    event_time: datetime | None = None,
    origin_step: int = 0,
    step_seconds: float | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        node = item.get("node")
        lane = item.get("lane", 0)
        expected = item.get("expected")
        if not isinstance(node, str) or not isinstance(lane, int):
            continue
        if not isinstance(expected, int | float) or isinstance(expected, bool):
            continue
        slot, keys = node_inputs.get(node, (None, []))
        target = keys[lane] if 0 <= lane < len(keys) else f"{node}[{lane}]"
        entry: dict[str, Any] = {
            "detector_id": node,
            "target": target,
            "slot": slot,
            "lead": item.get("lead"),
            "expected": float(expected),
            "lower": item.get("lower"),
            "upper": item.get("upper"),
        }
        issued = _build_issued_forecast(
            item.get("future"),
            event_time=event_time,
            origin_step=origin_step,
            step_seconds=step_seconds,
        )
        if issued is not None:
            entry["issued"] = issued
        out.append(entry)
    return out


def _extract_attributions(
    raw: Any,
    node_inputs: Mapping[str, tuple[str | None, list[str]]],
    key_to_reading: Mapping[str, str],
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        node = item.get("node")
        score = item.get("score")
        raw_features = item.get("feature_scores")
        if (
            not isinstance(node, str)
            or isinstance(score, bool)
            or not isinstance(score, int | float)
            or not math.isfinite(float(score))
            or not isinstance(raw_features, list)
            or not raw_features
        ):
            continue
        _, keys = node_inputs.get(node, (None, []))
        cleaned: list[tuple[str, float]] = []
        for lane, raw_val in enumerate(raw_features[:64]):
            if (
                isinstance(raw_val, bool)
                or not isinstance(raw_val, int | float)
                or not math.isfinite(float(raw_val))
            ):
                val = 0.0
            else:
                val = max(0.0, float(raw_val))
            raw_target = keys[lane] if lane < len(keys) else f"{node}[{lane}]"
            target = key_to_reading.get(raw_target, raw_target)
            cleaned.append((target, val))
        total = sum(val for _, val in cleaned)
        n = len(cleaned)
        cleaned.sort(key=lambda pair: -pair[1])
        attributions = [
            {
                "target": target,
                "score": round(val, 6),
                "share": round((val / total) if total > 0 else (1.0 / n), 4),
            }
            for target, val in cleaned
        ]
        out.append(
            {
                "detector_id": node,
                "score": float(score),
                "surprise": None,
                "attributions": attributions,
            }
        )
    return out


def _is_event(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("reason"), str)
        and isinstance(value.get("strength"), int | float)
        and not isinstance(value.get("strength"), bool)
    )


def _event_record(port: str, lane: int, value: dict[str, Any]) -> dict[str, Any]:
    record: dict[str, Any] = {
        "port": port,
        "lane": lane,
        "reason": value["reason"],
        "strength": float(value["strength"]),
    }
    evidence_from = value.get("evidence_from")
    evidence_to = value.get("evidence_to")
    if isinstance(evidence_from, int) and not isinstance(evidence_from, bool):
        record["evidence_from"] = evidence_from
    if isinstance(evidence_to, int) and not isinstance(evidence_to, bool):
        record["evidence_to"] = evidence_to
    return record


def _extract_events(
    ports: dict[str, Any], *, wired_sources: frozenset[str] = frozenset()
) -> list[dict[str, Any]]:
    fired: list[dict[str, Any]] = []
    for port, value in ports.items():
        if "." not in port or value is None or port in wired_sources:
            continue
        if _is_event(value):
            fired.append(_event_record(port, 0, value))
        elif isinstance(value, list):
            for lane, item in enumerate(value):
                if _is_event(item):
                    fired.append(_event_record(port, lane, item))
    return fired


def _extract_score(
    ports: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    wired_sources: frozenset[str] = frozenset(),
) -> float:
    if events:
        strengths = [
            abs(float(ev["strength"]))
            for ev in events
            if math.isfinite(float(ev["strength"]))
        ]
        if strengths:
            return max(strengths)
    scores: list[float] = []
    numeric: list[float] = []
    for port, value in ports.items():
        if "." not in port or value is None or port in wired_sources:
            continue
        items = value if isinstance(value, list) else [value]
        target = scores if port.rsplit(".", 1)[-1] == "score" else numeric
        target.extend(
            float(item)
            for item in items
            if isinstance(item, int | float)
            and not isinstance(item, bool)
            and math.isfinite(float(item))
        )
    chosen = scores or numeric
    return max(chosen) if chosen else 0.0


def _resolve_host_command(cfg: ComponentGraphExecutionConfig) -> list[str]:
    if cfg.host_command:
        return list(cfg.host_command)
    return [os.environ.get("COMPONENT_HOST", DEFAULT_HOST_BINARY)]


def _resolve_library_dir(cfg: ComponentGraphExecutionConfig) -> Path:
    if cfg.library_dir:
        return Path(cfg.library_dir)
    return get_component_settings().COMPONENT_LIBRARY_DIR


def _default_host_call_handler(
    graph: dict[str, Any],
) -> Callable[[Mapping[str, Any]], dict[str, Any]] | None:
    if not graph_uses_remote_models(graph):
        return None
    settings = ForecastClientSettings()
    has_endpoint = bool(
        settings.FORECAST_API_URL.strip() or settings.GPU_INFERENCE_API_URL.strip()
    )
    client = inference_router() if has_endpoint else None
    return lambda msg: handle_host_call(msg, client, retryable_unavailable=True)


class ComponentGraphDetectionService:
    """Run a pinned `aberration.graph/1` monitor via `aberration-host stream`."""

    def __init__(
        self,
        config: AnomalyDetectionConfig,
        *,
        restore_keyframe: dict[str, Any] | None = None,
        host_call_handler: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        if config.component_graph is None:
            raise ValueError(
                "ComponentGraphDetectionService requires config.component_graph"
            )
        self.config = config
        self._graph_config = config.component_graph
        self._wired_sources = _wired_sources(self._graph_config.graph)
        self._node_inputs = _node_input_sources(
            self._graph_config.graph, self._graph_config.input_lanes
        )
        self._key_to_reading = {
            item.input_key: item.reading_id
            for item in self._graph_config.bindings
            if item.input_key and item.reading_id
        }
        self.processed_count = 0
        self.last_checkpoint = 0
        self.anomaly_count = 0
        self._last_ports: dict[str, Any] = {}
        self._last_fired: list[dict[str, Any]] = []
        self._last_observation_at: datetime | None = None
        self._last_input_timestamps: dict[str, Any] = {}
        self._recent_timestamps: deque[float] = deque(maxlen=32)

        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-component-graph-")
        tmp_path = Path(self._tmpdir.name)
        graph_path = tmp_path / "graph.json"
        graph_path.write_text(
            json.dumps(self._graph_config.graph, sort_keys=True),
            encoding="utf-8",
        )
        restore_path: Path | None = None
        if restore_keyframe is not None:
            restore_path = tmp_path / "restore.jsonl"
            restore_path.write_text(
                json.dumps(restore_keyframe, sort_keys=True) + "\n",
                encoding="utf-8",
            )

        effective_handler = (
            host_call_handler
            if host_call_handler is not None
            else _default_host_call_handler(self._graph_config.graph)
        )
        self._loop_runner = _AsyncLoopThread()
        self._runner = ComponentGraphRunner(
            command=_resolve_host_command(self._graph_config),
            graph_path=graph_path,
            library_dir=_resolve_library_dir(self._graph_config),
            fuel=self._graph_config.fuel,
            max_stale_ms=self._graph_config.max_stale_ms,
            host_call_handler=effective_handler,
        )
        try:
            self._loop_runner.run(self._runner.start(restore_path=restore_path))
        except Exception:
            self.shutdown()
            raise

    def _estimate_step_seconds(self) -> float | None:
        if len(self._recent_timestamps) < 2:
            return None
        deltas = [
            b - a
            for a, b in zip(
                self._recent_timestamps,
                list(self._recent_timestamps)[1:],
                strict=False,
            )
            if b > a
        ]
        if not deltas:
            return None
        step = float(median(deltas))
        return step if math.isfinite(step) and step > 0 else None

    @classmethod
    def from_checkpoint_data(
        cls,
        checkpoint: dict[str, Any],
        config: AnomalyDetectionConfig,
    ) -> "ComponentGraphDetectionService":
        keyframe = checkpoint.get("keyframe")
        if not isinstance(keyframe, dict):
            raise ValueError("Component graph checkpoint is missing 'keyframe'")
        service = cls(config, restore_keyframe=keyframe)
        service.processed_count = int(checkpoint.get("processed_count", 0))
        service.last_checkpoint = int(
            checkpoint.get("last_checkpoint", service.processed_count)
        )
        service.anomaly_count = int(checkpoint.get("anomaly_count", 0))
        return service

    def _pack_inputs(self, data: Mapping[str, Any]) -> dict[str, list[float | None]]:
        inputs: dict[str, list[float | None]] = {}
        for input_id, keys in self._graph_config.input_lanes.items():
            lanes: list[float | None] = []
            for key in keys:
                raw = data.get(key)
                if isinstance(raw, int | float) and not isinstance(raw, bool):
                    lanes.append(float(raw))
                else:
                    lanes.append(None)
            inputs[input_id] = lanes
        return inputs

    def process_data_point(
        self,
        data: dict[str, Any],
        topic: str | None = None,
        charger_id: str | None = None,
        timestamp: float | None = None,
    ) -> AnomalyResult:
        now_seconds = timestamp if timestamp is not None else time.time()
        time_ms = round(now_seconds * 1000)
        inputs = self._pack_inputs(data)

        try:
            response = self._loop_runner.run(self._runner.step(time_ms, inputs))
        except ComponentStepError as error:
            raise FatalExecutionError(str(error)) from error

        self._recent_timestamps.append(now_seconds)
        event_time = datetime.fromtimestamp(now_seconds, tz=UTC)
        self.processed_count += 1

        ports = response.get("ports")
        if not isinstance(ports, dict):
            ports = {}
        events = _extract_events(ports, wired_sources=self._wired_sources)
        forecasts = _extract_forecasts(
            response.get("forecasts"),
            self._node_inputs,
            event_time=event_time,
            origin_step=self.processed_count,
            step_seconds=self._estimate_step_seconds(),
        )
        attributions = _extract_attributions(
            response.get("attributions"),
            self._node_inputs,
            self._key_to_reading,
        )
        score = _extract_score(ports, events, wired_sources=self._wired_sources)
        is_anomaly = bool(events) and not self.config.shadow
        severity = (
            "normal" if not is_anomaly else ("high" if abs(score) >= 10.0 else "medium")
        )

        if is_anomaly:
            self.anomaly_count += 1
        self._last_ports = ports
        self._last_fired = events

        component_context: dict[str, Any] = {
            "phase": "operational",
            "sequence_number": self.processed_count,
            "tested_count": self.processed_count,
            "anomaly_score": score,
            "threshold": 1.0,
            "alarm_fired": is_anomaly,
            "alarm_muted": bool(events) and self.config.shadow,
            "fired": events,
            "ports": ports,
        }
        if self._runner.waiting_for_model:
            component_context["waiting_for_model"] = self._runner.waiting_for_model
        context: dict[str, Any] = {"component_graph": component_context}
        if forecasts:
            context["forecasts"] = forecasts
        if attributions:
            context["detectors"] = attributions
        return AnomalyResult(
            anomaly_score=score,
            is_anomaly=is_anomaly,
            severity=severity,
            timestamp=event_time,
            model_info={
                "model_type": "component_graph",
                "strategy": "component_graph",
                "graph_title": self._graph_config.graph.get("title"),
                "fired": events,
                "shadow": self.config.shadow,
                **(
                    {"waiting_for_model": self._runner.waiting_for_model}
                    if self._runner.waiting_for_model
                    else {}
                ),
            },
            raw_data=dict(data),
            processed_features=ports,
            topic=topic,
            charger_id=charger_id,
            context=context,
        )

    def get_model_info(self) -> dict[str, Any]:
        phase = self.checkpoint_phase()
        info: dict[str, Any] = {
            "model_type": "component_graph",
            "strategy": "component_graph",
            "processed_count": self.processed_count,
            "anomaly_count": self.anomaly_count,
            "state": phase,
            "phase": phase,
            "graph_title": self._graph_config.graph.get("title"),
        }
        if self._runner.waiting_for_model:
            info["waiting_for_model"] = self._runner.waiting_for_model
        return info

    def checkpoint_phase(self) -> str:
        return "operational"

    def export_checkpoint(self) -> dict[str, Any]:
        try:
            keyframe = self._loop_runner.run(self._runner.snapshot())
        except ComponentStepError as error:
            raise FatalExecutionError(str(error)) from error
        self.last_checkpoint = self.processed_count
        return {
            "processed_count": self.processed_count,
            "last_checkpoint": self.last_checkpoint,
            "anomaly_count": self.anomaly_count,
            "keyframe": keyframe,
        }

    def refresh_background_state(self) -> None:
        return None

    def wait_for_background(self) -> None:
        return None

    def get_pipeline_state(self) -> dict[str, Any] | None:
        return {
            "engine": "component_graph",
            "processed_count": self.processed_count,
            "ports": dict(self._last_ports),
            "fired": list(self._last_fired),
            "observed_at": (
                self._last_observation_at.isoformat()
                if self._last_observation_at is not None
                else None
            ),
        }

    def attach_observation_metadata(
        self, timestamp: datetime, input_timestamps: dict[str, Any]
    ) -> None:
        self._last_observation_at = timestamp
        self._last_input_timestamps = dict(input_timestamps)

    def shutdown(self) -> None:
        try:
            self._loop_runner.run(self._runner.close())
        finally:
            self._loop_runner.close()
            self._tmpdir.cleanup()
