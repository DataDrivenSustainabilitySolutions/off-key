"""Live RADAR detector backed by a pinned WebAssembly component graph."""

import asyncio
import json
import math
import os
import tempfile
import threading
import time
from collections.abc import Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from off_key_core.schemas.radar_launch import ComponentGraphExecutionConfig

from .component_runner import ComponentGraphRunner, ComponentStepError
from .config.config import AnomalyDetectionConfig
from .execution_errors import FatalExecutionError
from .models import AnomalyResult

DEFAULT_HOST_BINARY = "aberration-host"
DEFAULT_LIBRARY_DIR = "components/dist"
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
    numeric: list[float] = []
    for port, value in ports.items():
        if "." not in port or value is None or port in wired_sources:
            continue
        items = value if isinstance(value, list) else [value]
        numeric.extend(
            float(item)
            for item in items
            if isinstance(item, int | float)
            and not isinstance(item, bool)
            and math.isfinite(float(item))
        )
    return max(numeric) if numeric else 0.0


def _resolve_host_command(cfg: ComponentGraphExecutionConfig) -> list[str]:
    if cfg.host_command:
        return list(cfg.host_command)
    return [os.environ.get("COMPONENT_HOST", DEFAULT_HOST_BINARY)]


def _resolve_library_dir(cfg: ComponentGraphExecutionConfig) -> Path:
    if cfg.library_dir:
        return Path(cfg.library_dir)
    return Path(os.environ.get("COMPONENT_LIBRARY_DIR", DEFAULT_LIBRARY_DIR))


class ComponentGraphDetectionService:
    """Run a pinned `aberration.graph/1` monitor via `aberration-host stream`."""

    def __init__(
        self,
        config: AnomalyDetectionConfig,
        *,
        restore_keyframe: dict[str, Any] | None = None,
    ) -> None:
        if config.component_graph is None:
            raise ValueError(
                "ComponentGraphDetectionService requires config.component_graph"
            )
        self.config = config
        self._graph_config = config.component_graph
        self._wired_sources = _wired_sources(self._graph_config.graph)
        self.processed_count = 0
        self.last_checkpoint = 0
        self.anomaly_count = 0
        self._last_ports: dict[str, Any] = {}
        self._last_fired: list[dict[str, Any]] = []
        self._last_observation_at: datetime | None = None
        self._last_input_timestamps: dict[str, Any] = {}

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

        self._loop_runner = _AsyncLoopThread()
        self._runner = ComponentGraphRunner(
            command=_resolve_host_command(self._graph_config),
            graph_path=graph_path,
            library_dir=_resolve_library_dir(self._graph_config),
            fuel=self._graph_config.fuel,
            max_stale_ms=self._graph_config.max_stale_ms,
        )
        try:
            self._loop_runner.run(self._runner.start(restore_path=restore_path))
        except Exception:
            self.shutdown()
            raise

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

    def process_data_point(
        self,
        data: dict[str, Any],
        topic: str | None = None,
        charger_id: str | None = None,
        timestamp: float | None = None,
    ) -> AnomalyResult:
        now_seconds = timestamp if timestamp is not None else time.time()
        time_ms = round(now_seconds * 1000)
        inputs: dict[str, list[float | None]] = {}
        for input_id, keys in self._graph_config.input_lanes.items():
            lanes: list[float | None] = []
            for key in keys:
                raw = data.get(key)
                if raw is None or isinstance(raw, bool):
                    lanes.append(None)
                elif isinstance(raw, int | float):
                    lanes.append(float(raw))
                else:
                    lanes.append(None)
            inputs[input_id] = lanes

        try:
            response = self._loop_runner.run(self._runner.step(time_ms, inputs))
        except ComponentStepError as error:
            raise FatalExecutionError(str(error)) from error

        ports = response.get("ports")
        if not isinstance(ports, dict):
            ports = {}
        events = _extract_events(ports, wired_sources=self._wired_sources)
        score = _extract_score(ports, events, wired_sources=self._wired_sources)
        is_anomaly = bool(events) and not self.config.shadow
        severity = (
            "normal" if not is_anomaly else ("high" if abs(score) >= 10.0 else "medium")
        )

        self.processed_count += 1
        if is_anomaly:
            self.anomaly_count += 1
        self._last_ports = ports
        self._last_fired = events

        event_time = datetime.fromtimestamp(now_seconds, tz=UTC)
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
            },
            raw_data=dict(data),
            processed_features=ports,
            topic=topic,
            charger_id=charger_id,
            context={
                "component_graph": {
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
            },
        )

    def get_model_info(self) -> dict[str, Any]:
        phase = self.checkpoint_phase()
        return {
            "model_type": "component_graph",
            "strategy": "component_graph",
            "processed_count": self.processed_count,
            "anomaly_count": self.anomaly_count,
            "state": phase,
            "phase": phase,
            "graph_title": self._graph_config.graph.get("title"),
        }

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
