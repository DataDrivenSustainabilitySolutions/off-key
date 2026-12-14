"""Run one detection design over historical points, as a live monitor would.

Each point goes through the same message processor, alignment and detector as
live MQTT input. Only the clocks differ: both read the time of the point being
replayed, so how long a value stays usable is measured in the data's own time
instead of the wall clock. Background fitting is awaited, so no point is
discarded while a static baseline trains and a replay is reproducible.

A replay also keeps what a few observations looked like at every step: the
values that went in and came out, as the live diagnostics preview them.
"""

import os
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aberrant import __version__ as aberrant_version
from off_key_core.models.dojo_runs import DOJO_SENSOR_KEY_STRATEGY
from off_key_core.schemas.dojo import MAX_STEP_SAMPLES, RunAlignment
from off_key_core.schemas.pipelines import PipelineExecutionConfig
from off_key_core.utils.numbers import finite_float

from ..adaptive_detector import AdaptiveStreamDetectionService
from ..calibration_comparison import CalibrationComparison
from ..config.config import AnomalyDetectionConfig
from ..coverage import CoverageTracker
from ..detector_handle import DetectorHandle
from ..detector_services import detector_service_class
from ..feature_validation import TelemetryFeatureValidator
from ..memory import MemoryManager
from ..message_processor import MessageProcessor
from ..models import AnomalyResult, Reading, inference_key, strategy_context_key
from ..pipelines.diagnostics import PipelineDiagnostics

SENSOR_KEY_STRATEGY = DOJO_SENSOR_KEY_STRATEGY
# A run keeps the steps of this many observations at least, and fewer than
# twice as many, spread evenly from its first result to its last.
STEP_SAMPLES = MAX_STEP_SAMPLES // 2
# Which code replays, so results name what made them.
ENGINE = {
    "revision": os.environ.get("OFF_KEY_REVISION", "unknown"),
    "aberrant": aberrant_version,
}


@dataclass(frozen=True)
class ReplayResult:
    sequence: int
    timestamp: datetime
    phase: str
    score: float | None
    threshold: float | None
    alarm: bool
    # One bit per compared calibration method that would alarm; none where
    # the run compares no methods or was still learning.
    method_alarms: int | None = None
    # The design's learning policy kept the detectors from learning it.
    withheld: bool = False


class _ReplayClock:
    """Both clocks of the alignment cache, set to the replayed point's time."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def detection_config(
    execution: PipelineExecutionConfig, alignment: RunAlignment, memory_limit_mb: int
) -> AnomalyDetectionConfig:
    payload: dict[str, Any] = {
        "pipeline": execution.model_dump(mode="json"),
        "sensor_key_strategy": SENSOR_KEY_STRATEGY,
        "hold_intervals": alignment.hold_intervals,
        "minimum_hold_seconds": alignment.minimum_hold_seconds,
        "memory_limit_mb": memory_limit_mb,
    }
    if alignment.replay_order != "delivery":
        # In event-time replay every point arrives exactly at its own timestamp.
        # Delivery-order replay keeps the live future_tolerance_seconds default
        # so positive client clock skew accepted live replays identically.
        payload["future_tolerance_seconds"] = 0.0
    return AnomalyDetectionConfig.model_validate(payload)


class Replay:
    """Feed points in time or delivery order; collect one compact row per result."""

    def __init__(
        self, config: AnomalyDetectionConfig, comparison: dict[str, Any] | None = None
    ) -> None:
        """`comparison` is the run's ``calibration_comparison``, if it has one."""
        self._clock = _ReplayClock()
        service_cls = detector_service_class(config)
        service = service_cls(config)
        self.comparison: CalibrationComparison | None = None
        if comparison is not None:
            if not isinstance(service, AdaptiveStreamDetectionService):
                raise ValueError("Only a boundary on scores can be compared")
            self.comparison = service.comparison = CalibrationComparison(
                service.plan,
                comparison["methods"],
                alpha=comparison["alpha"],
                consecutive=comparison["consecutive"],
            )
        self.detector = DetectorHandle(service)
        self.coverage = CoverageTracker()
        self.processor = MessageProcessor(
            detector=self.detector,
            feature_validator=TelemetryFeatureValidator(),
            memory_manager=MemoryManager(max_memory_mb=config.memory_limit_mb),
            inputs=config.pipeline.bindings,
            timing=config.timing(),
            held=config.pipeline.held_seconds,
            coverage=self.coverage,
            clock=self._clock,
            monotonic=self._clock,
        )
        self.sequence = 0
        self.alarm_count = 0
        self._waiting: Counter[str] = Counter()
        self.samples: list[dict[str, Any]] = []
        self._diagnostics = getattr(service, "diagnostics", None)
        self._sample_every = 1
        self._sample_at = 1

    def step(
        self,
        reading_id: str,
        timestamp: float,
        value: float,
        *,
        received_at: float | None = None,
        log_seq: int | None = None,
    ) -> ReplayResult | None:
        """Replay one point. A detector failure raises FatalExecutionError."""
        receipt_ts = timestamp if received_at is None else received_at
        self._clock.now = receipt_ts
        diagnostics = (
            self._diagnostics if self.sequence + 1 >= self._sample_at else None
        )
        if diagnostics is not None:
            diagnostics.sample_next()
        event_dt = datetime.fromtimestamp(timestamp, UTC)
        received_dt = datetime.fromtimestamp(receipt_ts, UTC)
        reading = Reading(
            reading_id=reading_id,
            value=value,
            event_at=event_dt,
            received_at=received_dt,
            received_monotonic=receipt_ts,
            log_seq=log_seq,
        )
        result = self.processor.process(reading)
        self.detector.primary_service.wait_for_background()
        if result is None:
            status = self.processor.last_alignment_status
            # Rejections and stale readings are counted by the coverage tracker.
            if status and status not in {
                "observation_rejected",
                "aligned",
                "stale_reading",
            }:
                self._waiting[status] += 1
            return None
        row = self._row(result)
        if diagnostics is not None:
            self._sample(diagnostics, row)
        return row

    def _sample(self, diagnostics: PipelineDiagnostics, row: ReplayResult) -> None:
        """Keep the steps of this result. A sample never fails a replay."""
        try:
            observation = diagnostics.snapshot()["observation"]
            if observation is None:
                return
            passes = observation["passes"]
            self.samples.append(
                {
                    "sequence": row.sequence,
                    "timestamp": row.timestamp.isoformat(),
                    "phase": row.phase,
                    # A step shows the pass it ran in: before learning where
                    # it scored, else the learning pass.
                    "steps": {
                        identifier: (
                            scored
                            if scored["state"] != "not_executed"
                            else passes["learn"].get(identifier, scored)
                        )
                        for identifier, scored in passes["score"].items()
                    },
                }
            )
        except Exception:
            return
        if len(self.samples) >= 2 * STEP_SAMPLES:
            # The length of a run is not known while it runs: drop every other
            # sample and take the next ones twice as far apart.
            self.samples = self.samples[::2]
            self._sample_every *= 2
        self._sample_at = row.sequence + self._sample_every

    def _row(self, result: AnomalyResult) -> ReplayResult:
        self.sequence += 1
        key = strategy_context_key(result.context)
        context = (result.context or {}).get(key, {}) if key else {}
        scored = inference_key(result.context) is not None
        score = None
        if scored:
            score = finite_float(
                context.get("p_value")
                if key == "static_conformal"
                else context.get("anomaly_score", result.anomaly_score)
            )
        if result.is_anomaly:
            self.alarm_count += 1
        return ReplayResult(
            sequence=self.sequence,
            timestamp=result.timestamp,
            phase=str(context.get("phase") or "unknown"),
            score=score,
            # A static baseline alarms on a martingale over its p-values, so
            # only an adaptive score has a threshold of its own.
            threshold=(
                finite_float(context.get("threshold"))
                if scored and key == "adaptive_stream"
                else None
            ),
            alarm=bool(result.is_anomaly),
            method_alarms=context.get("method_alarms"),
            withheld=bool(context.get("withheld")),
        )

    def stats(self) -> dict[str, int]:
        """Observations without a result, by reason."""
        dropped = self.coverage.snapshot().dropped_by_reason
        return dict(sorted({**self._waiting, **dropped}.items()))

    def close(self) -> None:
        self.detector.primary_service.shutdown()
