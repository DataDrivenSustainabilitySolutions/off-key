"""Threshold and boundary runs of the compiled pipeline graph.

Detectors that learn continuously warm up, then score and learn every
observation. Detectors fitted once buffer the training and calibration windows
and fit after them, while the others keep learning. They meet at the policy:
a fixed split freezes a threshold on the calibration window, a calibration
step that keeps adapting seeds its boundary there and moves it with every
scored observation.
"""

import concurrent.futures
import hashlib
import json
import logging
import math
import time
from collections import deque
from datetime import UTC, datetime
from enum import Enum
from typing import Any, NoReturn

import numpy as np
from aberrant import __version__ as aberrant_version
from aberrant.base import ModelProtocol
from aberrant.catalog import ResolvedDetectorConfig
from aberrant.compose import (
    GraphExecutionError,
    GraphPipeline,
    GraphStateUncertainError,
)
from off_key_core.models import ABERRANT_VERSION
from off_key_core.schemas.pipeline_versions import RULE_DETECTOR
from off_key_core.schemas.radar import (
    AdaptiveStreamConfig,
    FixedThresholdConfig,
    StaticBaselineConfig,
)

from .boundary import Judgement, ScoreBoundary, adapts
from .calibration_comparison import CalibrationComparison
from .config.config import AnomalyDetectionConfig
from .execution_errors import FatalExecutionError, ObservationRejected
from .forecast_band import forecast_entry
from .forecast_issuance import ForecastTimeline, issued_forecast
from .fusion import RankFusion, threshold_count
from .learning_gate import LearningGate
from .memory import process_rss_mb
from .models import AnomalyResult, inference_key
from .pipelines.adapters import adaptive_graph, resolved_detector_config
from .pipelines.batch import BatchBranches, NonFiniteFeatures, fit_batch_branches
from .pipelines.execution import PipelineExecutionMixin
from .pipelines.prepare import Withheld


class AdaptiveStreamState(Enum):
    WARMUP = "warmup"
    CALIBRATING = "calibrating"
    # Detectors fitted once beside the online ones fit after calibration.
    FITTING = "fitting"
    OPERATIONAL = "operational"
    FAILED = "failed"


class AdaptiveStreamDetectionService(PipelineExecutionMixin):
    """Detectors of any kind under a threshold or an adapting boundary."""

    # A boundary run of detectors fitted once takes its windows from the
    # static settings.
    _monitoring_settings: tuple[type, ...] = (
        AdaptiveStreamConfig,
        StaticBaselineConfig,
    )

    def __init__(
        self,
        config: AnomalyDetectionConfig,
        checkpoint: dict[str, Any] | None = None,
    ) -> None:
        self._fit_executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._fit_future: concurrent.futures.Future | None = None
        self._init_pipeline_execution(config)
        if not self._runs(self.plan):
            raise ValueError("Adaptive execution requires an adaptive pipeline")
        # The detectors that learn continuously, each in its own Aberrant graph.
        self.online_ids: list[str] = self._online_ids()
        self._scored_features: dict[str, float] | None = None
        # Other calibration methods tried on this run's scores; a Dojo replay
        # installs it, a monitor never has one.
        self.comparison: CalibrationComparison | None = None
        # The bound readings of the current observation, before any Prepare step.
        self._bound: dict[str, float] = {}
        # The learning policy kept the detectors from learning this observation.
        self._withheld = False
        self._forecast_timeline = ForecastTimeline()
        self.config = config
        adaptive_config = config.monitoring
        if not isinstance(adaptive_config, self._monitoring_settings) or (
            isinstance(adaptive_config, StaticBaselineConfig) and not adapts(self.plan)
        ):
            raise ValueError("adaptive_stream_config is required")
        self.adaptive_config = adaptive_config
        if aberrant_version != ABERRANT_VERSION:
            raise ValueError(
                "RADAR runtime does not match its generated Aberrant catalog"
            )
        self.logger = logging.getLogger(__name__)
        self._resolved_detectors = [
            resolved_detector_config(self.plan, identifier)
            for identifier in self.online_ids
        ]
        # A subclass can run designs whose detectors are all fitted once, which
        # have no detector that learns here.
        first = self._resolved_detectors[0] if self._resolved_detectors else None
        self._resolved_detector = first
        self.detector_config = None if first is None else first.config
        self.detector_fingerprint = None if first is None else first.fingerprint
        self.model_capabilities = {} if first is None else first.capabilities.as_dict()
        self.schema_signature = self._build_schema_signature(config)
        self._started_monotonic = time.monotonic()
        self.processing_times: deque[float] = deque(maxlen=1000)
        self.training_error: str | None = None
        if checkpoint is None:
            self._initialize_fresh()
        else:
            self._restore(checkpoint)
        self._raw_unit_interval_slots = self._unit_interval_slots()
        self._report_readiness()

    def _initialize_fresh(self) -> None:
        # Rule detectors learn nothing and read no step that learns, so a run
        # of them alone calibrates from its first observation.
        self.state = (
            AdaptiveStreamState.CALIBRATING
            if self._learns_nothing()
            else AdaptiveStreamState.WARMUP
        )
        self.feature_keys: list[str] = self._initial_feature_keys()
        # Validate constructors at startup, before subscribing or learning data.
        if self.plan.fused:
            self.pipelines = [
                adaptive_graph(
                    self.plan, self._observer(identifier), config, identifier
                )[0]
                for identifier, config in zip(
                    self.online_ids, self._resolved_detectors, strict=True
                )
            ]
        elif self._resolved_detector is not None:
            self.pipelines = [self._build_pipeline(self._resolved_detector)]
        else:
            self.pipelines = []
        self.pipeline: ModelProtocol | None = (
            self.pipelines[0] if self.pipelines else None
        )
        # One score per observation, or one list of scores with several detectors.
        self.calibration_scores: list = []
        self.fusion: RankFusion | None = None
        self.threshold_count: int | None = None
        self.threshold: float | None = None
        self.severity_scale = 0.0
        self.processed_count = 0
        self.warmup_count = 0
        self.calibration_count = 0
        self.operational_count = 0
        self.anomaly_count = 0
        self.last_checkpoint = 0
        self.learning_gate = self._learning_gate()
        self.batch = BatchBranches(
            self.plan,
            self.plan.batch_ids(),
            self.adaptive_config.training_window_size,
        )
        self.boundary = ScoreBoundary(self.plan) if adapts(self.plan) else None
        if self.state == AdaptiveStreamState.CALIBRATING:
            self._calibrate_or_fix()

    def _learning_gate(self) -> LearningGate:
        return LearningGate(self.plan.compiled.definition.settings.learning)

    def _learn_scored(self, data: dict[str, float], crossed: bool) -> None:
        """Learn a scored observation if the design's learning policy admits it."""
        admitted = self.learning_gate.admit(crossed, data)
        self._withheld = not admitted
        for observation in admitted:
            self._learn(observation)

    def _fixed_threshold(self) -> float | None:
        """The threshold the design sets, when it has no calibration step."""
        config = self.adaptive_config
        if not isinstance(config, AdaptiveStreamConfig):
            return None
        threshold = config.threshold_config
        return threshold.value if isinstance(threshold, FixedThresholdConfig) else None

    def _quantile(self) -> float:
        config = self.adaptive_config
        if not isinstance(config, AdaptiveStreamConfig):
            raise RuntimeError("A boundary run freezes no quantile")
        threshold = config.threshold_config
        assert threshold.mode == "calibrated_quantile"
        return threshold.quantile

    def _calibrate_or_fix(self) -> None:
        """Calibrate next, or, with a threshold the design sets, score at once."""
        fixed = self._fixed_threshold()
        if fixed is None:
            self.state = AdaptiveStreamState.CALIBRATING
            return
        self.threshold = fixed
        self.severity_scale = max(abs(fixed), 1.0)
        self.state = AdaptiveStreamState.OPERATIONAL
        self._log_calibrated()

    def _restore(self, checkpoint: dict[str, Any]) -> None:
        if checkpoint.get("schema_signature") != self.schema_signature:
            raise ValueError("Adaptive graph checkpoint configuration is incompatible")
        self.state = AdaptiveStreamState(checkpoint["adaptive_state"])
        self._restore_policy(checkpoint)
        self.feature_keys = list(checkpoint["feature_keys"])
        if checkpoint.get("detector_fingerprint") != self.detector_fingerprint:
            raise ValueError(
                "Adaptive checkpoint detector configuration is incompatible"
            )
        if checkpoint.get("detector_config") != self._detector_config():
            raise ValueError(
                "Adaptive checkpoint normalized configuration is incompatible"
            )
        self._restore_detectors(checkpoint)
        self.calibration_scores = list(checkpoint.get("calibration_scores", []))
        self.fusion = None
        self.threshold_count = None
        self.threshold = checkpoint.get("threshold")
        self.severity_scale = float(checkpoint["severity_scale"])
        self.processed_count = int(checkpoint.get("processed_count", 0))
        self.warmup_count = int(checkpoint.get("warmup_count", 0))
        self.calibration_count = int(checkpoint.get("calibration_count", 0))
        self.operational_count = int(checkpoint.get("operational_count", 0))
        self.anomaly_count = int(checkpoint.get("anomaly_count", 0))
        self.last_checkpoint = self.processed_count
        self.training_error = checkpoint.get("training_error")
        gate = checkpoint.get("learning_gate")
        self.learning_gate = (
            gate
            if isinstance(gate, LearningGate)
            and gate.policy == self._learning_gate().policy
            else self._learning_gate()
        )
        if len(self.pipelines) != len(self.online_ids) or (
            not self.feature_keys and self.processed_count != 0
        ):
            raise ValueError("Adaptive checkpoint is missing pipeline state")
        if self.state == AdaptiveStreamState.OPERATIONAL and self.threshold is None:
            raise ValueError("Operational adaptive checkpoint has no threshold")
        if any(
            not isinstance(graph, GraphPipeline) or graph.failed
            for graph in self.pipelines
        ):
            raise ValueError("Checkpoint has no usable adaptive graph")
        if self.state == AdaptiveStreamState.FAILED:
            raise ValueError("Failed adaptive executions cannot be restored")
        self._restore_prepare(checkpoint)
        self._resume_detectors(checkpoint)
        if self.state == AdaptiveStreamState.FITTING:
            self._submit_fit()

    def _resume_detectors(self, checkpoint: dict[str, Any]) -> None:
        if not self.plan.fused:
            if self.pipeline is not None:
                self.pipeline.observer = self._observe
            return
        for identifier, graph in zip(self.online_ids, self.pipelines, strict=True):
            graph.observer = self._observer(identifier)
        self._restore_fusion(checkpoint)

    def _restore_policy(self, checkpoint: dict[str, Any]) -> None:
        """The detectors fitted once and the calibration step, as checkpointed."""
        batch = checkpoint.get("batch")
        if not isinstance(batch, BatchBranches) or batch.detector_ids != (
            self.plan.batch_ids()
        ):
            raise ValueError("Checkpoint is missing the detectors fitted once")
        if self.state == AdaptiveStreamState.OPERATIONAL and not batch.fitted:
            raise ValueError("Operational checkpoint has unfitted detectors")
        self.batch = batch
        self.boundary = None
        if adapts(self.plan):
            boundary = checkpoint.get("boundary")
            if not isinstance(boundary, ScoreBoundary) or (
                boundary.settings != ScoreBoundary(self.plan).settings
            ):
                raise ValueError("Checkpoint is missing its calibration step")
            if self.state == AdaptiveStreamState.OPERATIONAL and not boundary.started:
                raise ValueError("Operational checkpoint has no calibrated boundary")
            self.boundary = boundary

    def _restore_fusion(self, checkpoint: dict[str, Any]) -> None:
        # A boundary comes back as it was; nothing is frozen again.
        if self.boundary is None and self.state == AdaptiveStreamState.OPERATIONAL:
            # The calibration scores give the same frozen threshold again.
            self._freeze_fusion()
            if self.threshold != checkpoint.get("threshold"):
                raise ValueError("Adaptive checkpoint threshold is inconsistent")

    def _restore_detectors(self, checkpoint: dict[str, Any]) -> None:
        """Every detector's graph, checked against its configuration."""
        if not self.plan.fused:
            self.pipeline = checkpoint["pipeline"]
            self.pipelines = [] if self.pipeline is None else [self.pipeline]
            return
        expected = [item.fingerprint for item in self._resolved_detectors]
        if checkpoint.get("detector_fingerprints") != expected:
            raise ValueError(
                "Adaptive checkpoint detector configuration is incompatible"
            )
        configs = [item.config.as_dict() for item in self._resolved_detectors]
        if checkpoint.get("detector_configs") != configs:
            raise ValueError(
                "Adaptive checkpoint normalized configuration is incompatible"
            )
        pipelines = checkpoint.get("pipelines")
        if not isinstance(pipelines, list) or len(pipelines) != len(configs):
            raise ValueError("Adaptive checkpoint is missing a detector's graph")
        self.pipelines = list(pipelines)
        self.pipeline = self.pipelines[0] if self.pipelines else None

    def _detector_config(self) -> dict[str, Any] | None:
        return None if self.detector_config is None else self.detector_config.as_dict()

    @classmethod
    def from_checkpoint_data(
        cls,
        checkpoint: dict[str, Any],
        config: AnomalyDetectionConfig,
    ) -> "AdaptiveStreamDetectionService":
        if checkpoint.get("strategy") != "adaptive_stream":
            raise ValueError("Checkpoint strategy does not match adaptive_stream")
        if checkpoint.get("aberrant_version") != aberrant_version:
            raise ValueError("Checkpoint aberrant version is incompatible")
        if checkpoint.get("schema_signature") != cls._build_schema_signature(config):
            raise ValueError("Adaptive checkpoint configuration is incompatible")
        return cls(config, checkpoint=checkpoint)

    @classmethod
    def _build_schema_signature(cls, config: AnomalyDetectionConfig) -> str:
        return PipelineExecutionMixin._pipeline_signature(
            cls._settings_signature(config), config
        )

    @classmethod
    def _settings_signature(cls, config: AnomalyDetectionConfig) -> str:
        adaptive_config = config.monitoring
        if not isinstance(adaptive_config, cls._monitoring_settings):
            raise ValueError("Adaptive detector requires adaptive_stream configuration")
        payload = {
            "strategy": "adaptive_stream",
            # Named after the settings it holds, which a run of detectors
            # fitted once takes from the static baseline's.
            f"{adaptive_config.strategy}_config": adaptive_config.model_dump(
                mode="json", exclude_none=True, exclude={"strategy"}
            ),
            "subscription_topics": sorted(config.subscription_topics),
            "sensor_key_strategy": config.sensor_key_strategy,
            "timing": config.timing().model_dump(mode="json"),
            "aberrant_version": aberrant_version,
        }
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(serialized.encode()).hexdigest()

    @staticmethod
    def _runs(plan) -> bool:
        mixed = bool(plan.batch_ids()) and bool(plan.streaming_ids())
        return (
            plan.execution.definition.lane == "adaptive_stream" or adapts(plan) or mixed
        )

    def _online_ids(self) -> list[str]:
        return self.plan.streaming_ids()

    def _learns_nothing(self) -> bool:
        """Whether every detector of the run follows a rule."""
        return all(
            self.plan.nodes[identifier].component == RULE_DETECTOR
            for identifier in self.plan.detector_ids
        )

    def _initial_feature_keys(self) -> list[str]:
        return sorted(slot.id for slot in self.plan.compiled.definition.input_slots)

    def _build_pipeline(self, config: ResolvedDetectorConfig) -> ModelProtocol:
        return adaptive_graph(self.plan, self._observe, config)[0]

    def process_data_point(
        self,
        data: dict[str, Any],
        topic: str | None = None,
        charger_id: str | None = None,
        timestamp: float | None = None,
    ) -> AnomalyResult:
        if self._execution_failed or self._pipeline_failed():
            raise FatalExecutionError(
                self.training_error or "Pipeline execution has failed"
            )
        bound = self._validated_observation(data)
        self._scored_features = None
        self._detector_results: list[dict[str, Any]] | None = None
        self._forecasts: list[dict[str, Any]] | None = None
        self._method_alarms: int | None = None
        self._withheld = False
        self._diagnose(
            self.diagnostics.begin, self.processed_count + 1, self.state.value
        )
        try:
            result = self._process(bound, topic, charger_id, timestamp)
            result.raw_data = dict(data)
            result.processed_features = self._scored_features
            self._record_result(result)
            return result
        except ObservationRejected:
            raise
        except Exception as error:
            self._execution_failed = True
            self.state = AdaptiveStreamState.FAILED
            self.training_error = str(error)
            identifier = self._failure_node(error)
            self._diagnose(self.diagnostics.fail, identifier, error)
            raise FatalExecutionError(str(error), node_id=identifier) from error
        finally:
            self._diagnose(self.diagnostics.finish)

    def _validated_observation(self, data):
        try:
            if not isinstance(data, dict):
                raise ObservationRejected("Pipeline inputs must be a feature mapping")
            bound = self.plan.bind(data)
            if not all(
                isinstance(value, bool | str) or math.isfinite(value)
                for value in bound.values()
            ):
                raise ObservationRejected("Pipeline inputs must be finite")
            for slot in self._raw_unit_interval_slots:
                value = bound[slot]
                if isinstance(value, bool | str) or not 0.0 <= value <= 1.0:
                    raise ObservationRejected(
                        f"Raw feature {slot!r} must be in [0, 1] for this detector"
                    )
        except (TypeError, ValueError, OverflowError) as error:
            raise ObservationRejected(str(error)) from error
        return bound

    def _unit_interval_slots(self) -> frozenset[str]:
        """Readings a detector that needs [0, 1] values scores without a step."""
        return frozenset(
            slot
            for identifier, resolved in zip(
                self.online_ids, self._resolved_detectors, strict=True
            )
            if resolved.capabilities.requires_unit_interval
            for feature in self.plan.compiled.features[
                self.plan.detector_inputs[identifier]
            ]
            if feature.raw
            for slot in feature.slots
        )

    def _process(
        self,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        timestamp: float | None = None,
    ) -> AnomalyResult:
        # Binding has checked the schema and finiteness; failures stop the run.
        started = time.time()
        self._bound = data
        prepared = self._prepared(data, timestamp)
        if isinstance(prepared, Withheld):
            self.processed_count += 1
            return self._result(
                data, 0.0, False, prepared.reason, topic, charger_id, started
            )
        return self._process_current_state(prepared, topic, charger_id, started)

    def _process_current_state(
        self,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        self._publish_fit()
        if self.state == AdaptiveStreamState.FITTING:
            # The online detectors keep learning while the others fit.
            self._learn(data)
            self.processed_count += 1
            return self._result(data, 0.0, False, "fitting", topic, charger_id, started)
        if self.state == AdaptiveStreamState.WARMUP:
            return self._process_warmup(data, topic, charger_id, started)
        if self.state == AdaptiveStreamState.CALIBRATING:
            return self._process_calibration(data, topic, charger_id, started)
        if self.state == AdaptiveStreamState.OPERATIONAL:
            return self._process_operational(data, topic, charger_id, started)
        raise RuntimeError(self.training_error or "Adaptive detector failed")

    def _process_warmup(
        self,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        self._learn(data)
        # Warm-up ends when every detector is ready: the slowest one counts.
        # Without a detector that learns here, every observation counts.
        self.warmup_count = min(
            (graph.last_learning_outcome.model_updates for graph in self.pipelines),
            default=self.warmup_count + 1,
        )
        self.processed_count += 1
        if self.warmup_count >= self.adaptive_config.training_window_size and all(
            graph.readiness.ready for graph in self.pipelines
        ):
            self._calibrate_or_fix()
            self.logger.info(
                "event=radar.adaptive_warmup_complete warmup_count=%s "
                "processed_count=%s",
                self.warmup_count,
                self.processed_count,
            )
        if self.batch.detector_ids:
            self.batch.training.append(self.batch.vector(data))
        return self._result(data, 0.0, False, "warmup", topic, charger_id, started)

    def _process_calibration(
        self,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        if self.boundary is not None:
            return self._calibrate_boundary(data, topic, charger_id, started)
        if self.plan.fused:
            return self._calibrate_fused(data, topic, charger_id, started)
        score = self._score(data)
        self._learn(data)
        self.calibration_scores.append(score)
        self.calibration_count += 1
        self.processed_count += 1
        if self.calibration_count >= self.adaptive_config.calibration_window_size:
            self.threshold = float(
                np.quantile(
                    np.asarray(self.calibration_scores, dtype=float),
                    self._quantile(),
                    method="higher",
                )
            )
            self.severity_scale = max(
                abs(self.threshold),
                max(self.calibration_scores) - min(self.calibration_scores),
            )
            self._start_comparison([[item] for item in self.calibration_scores])
            self.state = AdaptiveStreamState.OPERATIONAL
            self._log_calibrated()
        return self._result(
            data, score, False, "calibration", topic, charger_id, started
        )

    def _process_operational(
        self,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        if self.boundary is not None:
            return self._judge(self.boundary, data, topic, charger_id, started)
        if self.threshold is None:
            raise RuntimeError("Adaptive threshold is not initialized")
        if self.plan.fused:
            score, is_anomaly = self._score_fused(data)
        else:
            score = self._score(data)
            # A threshold the design sets alarms at it; a calibrated one above it.
            is_anomaly = (
                score >= self.threshold
                if self._fixed_threshold() is not None
                else score > self.threshold
            )
        # Combined detectors meet as ranks, so no step's own score has a threshold.
        self._expect(None if self.plan.fused else self.threshold)
        self._learn_scored(data, is_anomaly)
        self._issue(None if self.plan.fused else self.threshold)
        # Like the run's own step, they see only what every detector took in.
        self._compare(
            [item["score"] for item in self._detector_results or []]
            if self.plan.fused
            else [score]
        )
        self.operational_count += 1
        self.processed_count += 1
        is_anomaly = self._raised(is_anomaly)
        if is_anomaly:
            self.anomaly_count += 1
        return self._result(
            data, score, is_anomaly, "operational", topic, charger_id, started
        )

    def _calibrate_boundary(
        self,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        """Keep every detector's score, or the observation for a detector that
        is fitted after the window; the boundary starts from them all."""
        scores = self._streaming_scores(data)
        self._learn(data)
        self._keep_calibration(data)
        self.calibration_scores.append(scores)
        self.calibration_count += 1
        self.processed_count += 1
        if self.calibration_count >= self.adaptive_config.calibration_window_size:
            self._finish_calibration()
        return self._result(data, 0.0, False, "calibration", topic, charger_id, started)

    def _judge(
        self,
        boundary: ScoreBoundary,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        judgement = boundary.judge(self._detector_scores(data))
        # One detector's raw score meets the boundary; ranks have no such band.
        self._expect(judgement.threshold if judgement.surprises is None else None)
        self._learn_scored(data, judgement.exceeded)
        # Only an observation every detector took in moves the boundary.
        boundary.learn(judgement)
        self._issue(boundary.next_threshold() if judgement.surprises is None else None)
        self._compare(list(judgement.scores))
        self.threshold = judgement.threshold
        self.operational_count += 1
        self.processed_count += 1
        alarm = self._raised(judgement.alarm)
        if alarm:
            self.anomaly_count += 1
            self.severity_scale = max(abs(self.threshold), boundary.spread())
        self._report_detectors(judgement)
        return self._result(
            data, judgement.value, alarm, "operational", topic, charger_id, started
        )

    def _streaming_scores(self, data: dict[str, float]) -> list[float]:
        """The scores of the detectors that learn here, in their order."""
        if self.plan.fused:
            return self._scores(data)
        return [] if self.pipeline is None else [self._score(data)]

    def _detector_scores(self, data: dict[str, float]) -> list[float]:
        """Every detector's score, in the run's order."""
        if self.plan.fused:
            return self._fused_scores(data)
        if self.pipeline is not None:
            return [self._score(data)]
        self._begin_pass("score")
        identifier = self.plan.detector_id
        score = self._batch_scores(data)[identifier]
        self._scored_features = self.batch.last_features[identifier]
        return [score]

    def _report_detectors(self, judgement: Judgement) -> None:
        if judgement.surprises is None:
            return
        # A surprise is shown as a share; how far a score is above its window
        # is in the combined value.
        self._detector_results = [
            {"detector_id": identifier, "score": score, "surprise": min(surprise, 1.0)}
            for identifier, score, surprise in zip(
                self.plan.detector_ids,
                judgement.scores,
                judgement.surprises,
                strict=True,
            )
        ]
        self._diagnose(self.diagnostics.detectors, self._detector_results)

    def _start_comparison(self, calibration: list[list[float]]) -> None:
        """Give a replay's other calibration methods the calibration window,
        one row of detector scores per observation."""
        if self.comparison is not None:
            self.comparison.start(calibration)

    def _compare(self, scores: list[float]) -> None:
        """Let a replay's other calibration methods judge the detector scores
        of the current observation."""
        if self.comparison is not None:
            alarms = self.comparison.observe(scores)
            # A muted observation raises no alarm under any calibration method.
            self._method_alarms = 0 if self._muting else alarms

    def _expect(self, threshold: float | None) -> None:
        """Keep what each forecaster step expected of the scored observation.

        `threshold` is the boundary on a single step's own score, if there is one.
        """
        entries = []
        for identifier, graph in zip(self.online_ids, self.pipelines, strict=False):
            features = self._scored_features
            if self.plan.fused:
                features = (features or {}).get(identifier)
            entry = forecast_entry(
                self.plan, identifier, graph.model, features, threshold
            )
            if entry is not None:
                entries.append(entry)
        self._forecasts = entries or None

    def _issue(self, threshold: float | None) -> None:
        """Keep the newly issued trajectory after learning successfully commits."""
        models = dict(zip(self.online_ids, self.pipelines, strict=False))
        for entry in self._forecasts or []:
            entry["issued"] = issued_forecast(
                models[entry["detector_id"]].model, threshold
            )

    def attach_observation_metadata(self, timestamp, input_timestamps):
        super().attach_observation_metadata(timestamp, input_timestamps)
        self._forecast_timeline.stamp(
            self._forecasts or [], self.plan, timestamp, input_timestamps
        )

    def _begin_pass(self, phase: str) -> None:
        """Start a score or learn pass's diagnostics at the bound readings."""
        self._diagnose(self.diagnostics.select_pass, phase)
        self.diagnostics.record(self.plan.source_id, self._bound, self._bound)

    def _score(self, data: dict[str, float]) -> float:
        self._begin_pass("score")
        try:
            score = float(self.pipeline.score_one(data))
        except GraphExecutionError as error:
            self._rolled_back(error)
        if not math.isfinite(score):
            raise ValueError("Aberrant returned a non-finite anomaly score")
        return score

    def _learn(self, data: dict[str, float]) -> None:
        self._begin_pass("learn")
        if self.plan.fused:
            self._learn_fused(data)
            return
        if self.pipeline is None:
            return
        try:
            self.pipeline.learn_one(data)
        except GraphExecutionError as error:
            self._rolled_back(error)
        self._diagnose(
            self.diagnostics.readiness, self.pipeline.node_states, self.pipeline
        )

    def _rolled_back(
        self,
        error: GraphExecutionError,
        graph: GraphPipeline | None = None,
        detector_id: str | None = None,
    ) -> NoReturn:
        """Skip an observation a step or the detector failed on, if no state changed.

        A score pass only reads committed state, and a learn pass that fails
        before the detector learns rolls every learner back. Both leave the run
        healthy. Uncertain state, from a detector failing while it learned, still
        fails the run.
        """
        graph = graph or self.pipeline
        if isinstance(error, GraphStateUncertainError) or graph.failed:
            raise error
        self._skip(self._failure_node(error, detector_id), "error", str(error))

    def _scores(self, data: dict[str, float]) -> list[float]:
        """Every detector's score; one that fails skips the observation for all."""
        self._begin_pass("score")
        scores = []
        for identifier, graph in zip(self.online_ids, self.pipelines, strict=True):
            try:
                score = float(graph.score_one(data))
            except GraphExecutionError as error:
                self._rolled_back(error, graph, identifier)
            if not math.isfinite(score):
                raise ValueError(
                    f"Aberrant returned a non-finite anomaly score for {identifier}"
                )
            scores.append(score)
        return scores

    def _fused_scores(self, data: dict[str, float]) -> list[float]:
        """Every detector's score, in the order the calibration scores keep."""
        online = dict(zip(self.online_ids, self._scores(data), strict=True))
        fitted = self._batch_scores(data)
        self._scored_features = {
            **(self._scored_features or {}),
            **self.batch.last_features,
        }
        return [
            online[identifier] if identifier in online else fitted[identifier]
            for identifier in self.plan.detector_ids
        ]

    def _batch_scores(self, data: dict[str, float]) -> dict[str, float]:
        """The score of each detector fitted once; a failure skips the observation."""
        if not self.batch.detector_ids:
            return {}
        try:
            return self.batch.scores(data, self.diagnostics)
        except NonFiniteFeatures as error:
            # Scoring only read fitted state, so the observation is skipped.
            self._skip(
                error.node_id or self.batch.detector_ids[0], "non_finite", str(error)
            )

    def _learn_fused(self, data: dict[str, float]) -> None:
        """Every detector learns the observation, after every one has scored it.

        A failure before any detector learned skips the observation, as with one
        detector. A detector that fails afterwards, with its graph rolled back,
        misses only this observation and counts a skip.
        """
        learned = False
        for identifier, graph in zip(self.online_ids, self.pipelines, strict=True):
            try:
                graph.learn_one(data)
            except GraphExecutionError as error:
                if (
                    not learned
                    or isinstance(error, GraphStateUncertainError)
                    or graph.failed
                ):
                    self._rolled_back(error, graph, identifier)
                self._diagnose(
                    self.diagnostics.rejected,
                    self._failure_node(error, identifier),
                    None,
                    "error",
                    str(error),
                )
                continue
            learned = True
            self._diagnose(
                self.diagnostics.readiness,
                graph.node_states,
                graph,
                identifier,
                self.plan.owned(identifier),
            )

    def _calibrate_fused(
        self,
        data: dict[str, float],
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        """Keep every detector's score; the combined threshold needs them all."""
        scores = self._scores(data)
        self._learn(data)
        self._keep_calibration(data)
        self.calibration_scores.append(scores)
        self.calibration_count += 1
        self.processed_count += 1
        self._detector_results = [
            {"detector_id": identifier, "score": score, "surprise": None}
            for identifier, score in zip(self.online_ids, scores, strict=True)
        ]
        if self.calibration_count >= self.adaptive_config.calibration_window_size:
            self._finish_calibration()
        return self._result(data, 0.0, False, "calibration", topic, charger_id, started)

    def _keep_calibration(self, data: dict[str, float]) -> None:
        """The detectors fitted once keep the observation to fit on."""
        if self.batch.detector_ids:
            self.batch.calibration.append(self.batch.vector(data))

    def _finish_calibration(self) -> None:
        """Freeze the policy once the calibration window is full, after fitting
        the detectors that learn once."""
        if self.batch.detector_ids:
            self.state = AdaptiveStreamState.FITTING
            self._submit_fit()
            self.logger.info(
                "event=radar.mixed_fitting_started calibration_count=%s",
                self.calibration_count,
            )
            return
        self._freeze_fusion()
        self.state = AdaptiveStreamState.OPERATIONAL
        self._log_calibrated()

    def _log_calibrated(self) -> None:
        self.logger.info(
            "event=radar.adaptive_calibration_complete threshold=%s "
            "calibration_count=%s processed_count=%s",
            self.threshold,
            self.calibration_count,
            self.processed_count,
        )

    def _freeze_fusion(self) -> None:
        """The threshold: the policy's quantile of the calibration observations'
        combined surprises, each against the other calibration scores. A boundary
        is seeded with the calibration window instead."""
        if self.boundary is not None:
            self._start_comparison(self.calibration_scores)
            self.boundary.start(self.calibration_scores)
            # The boundary keeps what it needs of them.
            self.calibration_scores = []
            self.threshold = self.boundary.next_threshold()
            self.severity_scale = max(abs(self.threshold), self.boundary.spread())
            return
        self._start_comparison(self.calibration_scores)
        self.fusion = RankFusion(self.calibration_scores, self.plan.fusion)
        self.threshold_count = threshold_count(self.fusion, self._quantile())
        self.threshold = self.fusion.value(self.threshold_count)
        values = [self.fusion.value(item) for item in self.fusion.calibration_counts()]
        self.severity_scale = max(abs(self.threshold), max(values) - min(values))

    def _score_fused(self, data: dict[str, float]) -> tuple[float, bool]:
        """The combined surprise, and whether it is above the frozen threshold."""
        if self.fusion is None or self.threshold_count is None:
            raise RuntimeError("Combined detector threshold is not initialized")
        scores = self._fused_scores(data)
        counts = self.fusion.counts(scores)
        combined = int(self.fusion.combined(counts))
        self._detector_results = [
            {
                "detector_id": identifier,
                "score": score,
                "surprise": int(count) / self.fusion.size,
            }
            for identifier, score, count in zip(
                self.plan.detector_ids, scores, counts, strict=True
            )
        ]
        self._diagnose(self.diagnostics.detectors, self._detector_results)
        return self.fusion.value(combined), combined > self.threshold_count

    def _observer(self, detector_id: str):
        """Events of one detector's graph, without the copies of shared steps."""
        owned = self.plan.owned(detector_id)

        def observe(event):
            if event.node_id == "$model":
                if event.phase == "score":
                    self._scored_features = {
                        **(self._scored_features or {}),
                        detector_id: dict(event.inputs),
                    }
                self.diagnostics.observe(event, detector_id)
            elif event.node_id in owned:
                self.diagnostics.observe(event)

        return observe

    def _report_readiness(self) -> None:
        if self.pipeline is None:
            return
        if not self.plan.fused:
            self._diagnose(
                self.diagnostics.readiness, self.pipeline.node_states, self.pipeline
            )
            return
        for identifier, graph in zip(self.online_ids, self.pipelines, strict=True):
            self._diagnose(
                self.diagnostics.readiness,
                graph.node_states,
                graph,
                identifier,
                self.plan.owned(identifier),
            )

    def _observe(self, event):
        if event.node_id == "$model" and event.phase == "score":
            self._scored_features = dict(event.inputs)
        self.diagnostics.observe(event)

    def _record_result(self, result):
        if inference_key(result.context) != "adaptive_stream":
            return
        self._diagnose(self.diagnostics.select_pass, "score")
        self.diagnostics.record(
            self.plan.policy_id,
            {"score": result.anomaly_score},
            float(result.is_anomaly),
        )
        self.diagnostics.record(
            self.plan.output_id,
            {"alarm": float(result.is_anomaly)},
            result.anomaly_score,
        )

    def _pipeline_failed(self) -> bool:
        return any(graph.failed for graph in self.pipelines)

    def _result(
        self,
        data: dict[str, float],
        score: float,
        is_anomaly: bool,
        phase: str,
        topic: str | None,
        charger_id: str | None,
        started: float,
    ) -> AnomalyResult:
        elapsed = time.time() - started
        self.processing_times.append(elapsed)
        threshold = self.threshold
        severity = "low"
        if is_anomaly:
            severity = (
                "high"
                if threshold is not None
                and self.severity_scale > 0
                and score - threshold >= self.severity_scale * 0.5
                else "medium"
            )
        return AnomalyResult(
            anomaly_score=score,
            is_anomaly=is_anomaly,
            severity=severity,
            timestamp=datetime.now(UTC),
            model_info={
                "strategy": "adaptive_stream",
                "model_type": self.adaptive_config.model_type,
            },
            raw_data=data,
            processed_features=None,
            topic=topic,
            charger_id=charger_id,
            context={
                "processing_time_ms": elapsed * 1000,
                "model_type": self.adaptive_config.model_type,
                "adaptive_stream": {
                    "phase": phase,
                    "state": self.state.value,
                    "training_window_size": self.adaptive_config.training_window_size,
                    "calibration_window_size": (
                        self.adaptive_config.calibration_window_size
                    ),
                    "warmup_count": self.warmup_count,
                    "calibration_count": self.calibration_count,
                    "sequence_number": self.operational_count,
                    "anomaly_score": score,
                    "threshold": threshold,
                    "alarm_fired": is_anomaly,
                    # The policy fired and the alarm was kept back, by a Mute
                    # alarms step or because the run is a shadow run.
                    **({"alarm_muted": True} if self._alarm_muted else {}),
                    # The learning policy kept the detectors from learning it.
                    **({"withheld": True} if self._withheld else {}),
                    "feature_keys": list(self.feature_keys),
                    # Each detector's score and surprise, so an alarm names
                    # the detector that drove it.
                    **(
                        {"detectors": self._detector_results}
                        if self.plan.fused and self._detector_results is not None
                        else {}
                    ),
                    # What each forecaster step expected, and its band.
                    **({"forecasts": self._forecasts} if self._forecasts else {}),
                    # One bit per compared calibration method that would alarm.
                    **(
                        {"method_alarms": self._method_alarms}
                        if self._method_alarms is not None
                        else {}
                    ),
                },
            },
        )

    def checkpoint_phase(self) -> str:
        """Current lifecycle phase, read without exporting detector state."""
        return self.state.value

    def export_checkpoint(self) -> dict[str, Any]:
        """Export state without I/O for the managed persistence barrier."""
        self._require_exportable()
        graphs = (
            {
                "pipelines": self.pipelines,
                "detector_configs": [
                    item.config.as_dict() for item in self._resolved_detectors
                ],
                "detector_fingerprints": [
                    item.fingerprint for item in self._resolved_detectors
                ],
            }
            if self.plan.fused
            else {"pipeline": self.pipeline}
        )
        return self._export_prepare(
            {
                "strategy": "adaptive_stream",
                "adaptive_state": self.state.value,
                "feature_keys": self.feature_keys,
                **graphs,
                "detector_config": self._detector_config(),
                "detector_fingerprint": self.detector_fingerprint,
                "severity_scale": self.severity_scale,
                "calibration_scores": self.calibration_scores,
                "threshold": self.threshold,
                "processed_count": self.processed_count,
                "warmup_count": self.warmup_count,
                "calibration_count": self.calibration_count,
                "operational_count": self.operational_count,
                "anomaly_count": self.anomaly_count,
                "learning_gate": self.learning_gate,
                "training_error": self.training_error,
                "schema_signature": self.schema_signature,
                "aberrant_version": aberrant_version,
                "batch": self.batch,
                "boundary": self.boundary,
            }
        )

    def _submit_fit(self) -> None:
        if self._fit_executor is None:
            self._fit_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self._fit_future = self._fit_executor.submit(
            fit_batch_branches,
            self.plan,
            list(self.batch.detector_ids),
            list(self.batch.training),
            list(self.batch.calibration),
            self.plan.compiled.definition.settings.seed,
        )

    def _publish_fit(self) -> None:
        """Freeze the policy once the detectors that learn once are fitted."""
        future = self._fit_future
        if (
            self.state != AdaptiveStreamState.FITTING
            or future is None
            or not future.done()
        ):
            return
        self._fit_future = None
        try:
            graph, detectors, columns = future.result()
        except Exception as error:
            self._execution_failed = True
            self.state = AdaptiveStreamState.FAILED
            self.training_error = str(error)
            identifier = self._failure_node(error, self.batch.detector_ids[0])
            self._diagnose(self.diagnostics.fail, identifier, error)
            raise FatalExecutionError(str(error), node_id=identifier) from error
        online = {
            identifier: [row[index] for row in self.calibration_scores]
            for index, identifier in enumerate(self.online_ids)
        }
        self.calibration_scores = [
            [
                float(online[identifier][row])
                if identifier in online
                else float(columns[identifier][row])
                for identifier in self.plan.detector_ids
            ]
            for row in range(self.calibration_count)
        ]
        self.batch.publish(graph, detectors)
        self._freeze_fusion()
        self.state = AdaptiveStreamState.OPERATIONAL
        self._diagnose(self._publish_fit_readiness)
        self._log_calibrated()

    def _publish_fit_readiness(self) -> None:
        if self.batch.graph is None:
            return
        for node in self.batch.graph.nodes:
            self.diagnostics.nodes[node.id].update(state="ready", ready=True)
        for identifier in self.batch.detector_ids:
            self.diagnostics.nodes[identifier].update(state="ready", ready=True)

    def refresh_background_state(self) -> None:
        """Publish a finished fit without waiting for the next observation."""
        self._publish_fit()

    def wait_for_background(self) -> None:
        """Block until the fit ends, so a replay discards no observation."""
        future = self._fit_future
        if future is not None:
            concurrent.futures.wait([future])

    def get_pipeline_state(self) -> dict[str, Any]:
        snapshot = self.diagnostics.snapshot()
        if self.pipeline is not None:
            # With several detectors, the slowest one says how far learning is.
            waiting = next(
                (graph for graph in self.pipelines if not graph.readiness.ready),
                self.pipeline,
            )
            snapshot["adaptive_learning"] = {
                "state": self.state.value,
                "model_updates": min(graph.model_updates for graph in self.pipelines),
                "warmup_updates": self.warmup_count,
                # A run of rule detectors has nothing to warm up.
                "warmup_required": (
                    0
                    if self._learns_nothing()
                    else self.adaptive_config.training_window_size
                ),
                "ready": waiting.readiness.ready,
                "reason": waiting.readiness.reason,
            }
        if self.batch.detector_ids:
            snapshot["batch_training"] = {
                "state": self.state.value,
                "training_samples": len(self.batch.training),
                "calibration_samples": len(self.batch.calibration),
                "frozen": self.batch.fitted,
            }
        snapshot.update(self._preparation())
        return snapshot

    def get_model_info(self) -> dict[str, Any]:
        calibration = (
            {}
            if self.boundary is None
            else {
                "calibration": {
                    **self.boundary.settings,
                    "exceedances_in_a_row": self.boundary.run,
                }
            }
        )
        return {
            **calibration,
            "strategy": "adaptive_stream",
            "state": self.state.value,
            "model_type": self.adaptive_config.model_type,
            **self._fused_info(),
            "catalog_id": (
                None if self.detector_config is None else self.detector_config.model.id
            ),
            "aberrant_version": aberrant_version,
            "detector_fingerprint": self.detector_fingerprint,
            "capabilities": self.model_capabilities,
            "processed_count": self.processed_count,
            "warmup_count": self.warmup_count,
            "calibration_count": self.calibration_count,
            "operational_count": self.operational_count,
            "anomaly_count": self.anomaly_count,
            "training_window_size": self.adaptive_config.training_window_size,
            "calibration_window_size": self.adaptive_config.calibration_window_size,
            "threshold": self.threshold,
            "training_error": self.training_error,
            **self._preparation(),
            "memory_usage_mb": process_rss_mb(),
            "avg_processing_time_ms": (
                sum(self.processing_times) / max(len(self.processing_times), 1) * 1000
            ),
            "uptime_seconds": time.monotonic() - self._started_monotonic,
        }

    def shutdown(self) -> None:
        if self._fit_future is not None and not self._fit_future.done():
            self._fit_future.cancel()
        if self._fit_executor is not None:
            self._fit_executor.shutdown(wait=False, cancel_futures=True)
