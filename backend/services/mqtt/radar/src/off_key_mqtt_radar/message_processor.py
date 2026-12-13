"""Turn each reading a monitor reads into an observation and a detector step.

A reading names its catalogue reading; the monitor's bindings give its input
key and entity. The latest value of every bound reading forms an observation,
which the detector scores.
"""

import logging
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from off_key_core.config.logs import logger
from off_key_core.schemas.pipelines import BoundInput
from off_key_core.schemas.radar import MonitorTiming

from .activity import ActivityTracker
from .coverage import CoverageTracker
from .detector_handle import DetectorHandle
from .execution_errors import FatalExecutionError, ObservationRejected
from .feature_validation import TelemetryFeatureValidator
from .memory import MemoryManager
from .models import AnomalyResult, Reading
from .runtime_checkpoint import ProcessorCheckpoint
from .state_cache import AlignmentUpdate, SensorStateCache


class MessageProcessingError(Exception):
    """Exception raised during message processing."""


class ValidationError(MessageProcessingError):
    """Exception raised when a value is not a usable number."""


class MessageProcessor:
    """Validate, align and score the readings of one monitor."""

    def __init__(
        self,
        detector: DetectorHandle,
        feature_validator: TelemetryFeatureValidator,
        memory_manager: MemoryManager,
        inputs: Iterable[BoundInput],
        timing: MonitorTiming | None = None,
        held: dict[str, float] | None = None,
        coverage: CoverageTracker | None = None,
        clock: Callable[[], float] | None = None,
        monotonic: Callable[[], float] | None = None,
    ):
        """
        Initialize message processor.

        Args:
            detector: Anomaly detection component
            feature_validator: Input validation component
            memory_manager: Memory management component
            inputs: The monitor's bound readings; each gives its input key
            timing: How long each reading's last value stays usable
            held: How long the design holds a reading's last value, by key
            clock, monotonic: Clocks for alignment; see SensorStateCache.
        """
        self.detector = detector
        self.feature_validator = feature_validator
        self.memory_manager = memory_manager
        self.coverage = coverage
        self.inputs = {item.reading_id: item for item in inputs}
        self._reading_ids = {
            item.input_key: item.reading_id for item in self.inputs.values()
        }
        self.required_sensors = {item.input_key for item in self.inputs.values()}
        self.discrete_sensors = {
            item.input_key
            for item in self.inputs.values()
            if item.value_type != "number"
        }
        # Activity ages inputs on the same clock that judges observations.
        self.activity = ActivityTracker(self.required_sensors, clock=monotonic)
        self.alignment = SensorStateCache(
            self.required_sensors,
            timing,
            held=held,
            discrete_sensors=self.discrete_sensors,
            clock=clock,
            monotonic=monotonic,
        )

        # Metrics
        self.received_message_count = 0
        self.message_count = 0
        self.anomaly_count = 0
        self.error_count = 0
        self.last_alignment_status: str | None = None

        self._log_context = {"component": "message_processor"}

    def export_counters(self) -> ProcessorCheckpoint:
        return ProcessorCheckpoint.model_validate(
            {name: getattr(self, name) for name in ProcessorCheckpoint.model_fields}
        )

    def restore_counters(self, counters: ProcessorCheckpoint) -> None:
        for name, value in counters.model_dump().items():
            setattr(self, name, value)

    def process(self, reading: Reading) -> AnomalyResult | None:
        """Score the observation this reading completes, if it completes one."""
        start_time = time.time()
        self._request_sample(reading)
        binding = self.inputs.get(reading.reading_id)
        try:
            if binding is None:
                raise ValidationError(f"Reading {reading.reading_id} is not bound")
            value = self._validated(
                binding.input_key, reading.value, binding.value_type
            )
            self.received_message_count += 1
            sample_timestamp = reading.effective_event_at.timestamp()

            aligned_features, alignment_context = self._align_features(
                binding.entity_id,
                binding.input_key,
                value,
                sample_timestamp=sample_timestamp,
                received_monotonic=reading.received_monotonic,
            )
            self.last_alignment_status = alignment_context.get("alignment_status")
            if self.last_alignment_status != "observation_rejected":
                self.activity.record_input(binding.input_key, reading)
            if aligned_features is None:
                return None

            result = self._detect_anomaly(
                aligned_features,
                binding,
                alignment_context=alignment_context,
            )
            self.activity.record_result(result)
            self._record_metrics(start_time, result)
            self._maybe_cleanup_memory()
            return result

        except FatalExecutionError:
            self.error_count += 1
            self._record_coverage_drop("fatal_execution")
            raise
        except ObservationRejected:
            self.error_count += 1
            self._record_coverage_drop("pipeline_observation_rejected")
            return None
        except ValidationError as e:
            logger.debug(
                "event=radar.reading_rejected reading_id=%s error=%s",
                reading.reading_id,
                str(e),
            )
            self.error_count += 1
            self._record_coverage_drop("invalid_features")
            return None
        except Exception as e:
            logger.error(
                "event=radar.message_processing_failed reading_id=%s error=%s",
                reading.reading_id,
                str(e),
                exc_info=True,
                extra=self._log_context,
            )
            self.error_count += 1
            self._record_coverage_drop("processing_error")
            return None

    def _request_sample(self, reading: Reading) -> None:
        """Refresh the diagnostic observation on the last reading of a read."""
        if not reading.sample:
            return
        diagnostics = getattr(self.detector.primary_service, "diagnostics", None)
        if diagnostics is not None:
            diagnostics.sample_next()

    def _record_coverage_drop(self, reason: str) -> None:
        if self.coverage is not None:
            self.coverage.record_drop(reason)

    def _validated(
        self,
        key: str,
        value: float | bool | str | None,
        value_type: str = "number",
    ) -> dict[str, float | bool | str]:
        """The reading as one typed feature, or ValidationError."""
        try:
            sanitized = self.feature_validator.validate_typed(key, value, value_type)
        except ValueError as e:
            raise ValidationError(str(e)) from e
        if not sanitized:
            raise ValidationError("The value is not valid for this reading type")
        return sanitized

    def _align_features(
        self,
        charger_id: str | None,
        sensor_type: str | None,
        data: dict[str, float | bool | str],
        sample_timestamp: float | None = None,
        received_monotonic: float | None = None,
    ) -> tuple[dict[str, float | bool | str] | None, dict[str, Any]]:
        """Form an observation from the latest value of every reading."""
        receipt = (
            {"received_monotonic": received_monotonic}
            if received_monotonic is not None
            else {}
        )
        update: AlignmentUpdate = self.alignment.update_with_status(
            charger_id or "",
            sensor_type or "",
            data,
            sample_timestamp=sample_timestamp,
            **receipt,
        )
        if update.status == "observation_rejected":
            self._record_coverage_drop(update.rejection_reason or update.status)
            return None, {
                "alignment_status": update.status,
                "rejection_reason": update.rejection_reason,
            }
        context: dict[str, Any] = {
            "alignment_status": update.status,
            "aligned_vector": bool(update.features and len(update.features) > 1),
            "required_sensor_count": len(self.required_sensors),
            "required_sensors": sorted(self.required_sensors),
            "sensor_ages": update.sensor_ages,
            "input_timestamps": update.input_timestamps,
            "sample_timestamp": update.sample_timestamp,
        }
        if update.status == "aligned":
            if update.held_sensors:
                context["held_sensors"] = list(update.held_sensors)
            return update.features, context
        if update.status == "missing_reading":
            context["missing_sensors"] = list(update.missing_sensors)
        elif update.status == "waiting_for_reading":
            context["pending_sensors"] = list(update.pending_sensors)
        elif update.status == "stale_reading":
            context["stale_sensors"] = list(update.stale_sensors)
            # The values were used up without an observation: a counted gap.
            self._record_coverage_drop("stale_reading")
            logger.warning(
                "event=radar.observation_dropped reason=stale_reading sensors=%s",
                ",".join(update.stale_sensors),
                extra=self._log_context,
            )
        return None, context

    def _detect_anomaly(
        self,
        features: dict[str, float | bool | str],
        binding: BoundInput,
        alignment_context: dict[str, Any],
    ) -> AnomalyResult:
        """Run the anomaly detector and return result."""
        # An observation is measured when its latest reading is.
        sample_timestamp = alignment_context["sample_timestamp"]
        input_timestamps = alignment_context["input_timestamps"]
        result = self.detector.process(
            features,
            topic=binding.accepted_topic,
            charger_id=binding.entity_id,
            timestamp=sample_timestamp,
        )
        result.readings = {
            self._reading_ids[key]: datetime.fromtimestamp(at, tz=UTC)
            for key, at in input_timestamps.items()
        }
        result.context = result.context or {}
        result.context["alignment"] = alignment_context
        result.context["sensor_ages"] = alignment_context["sensor_ages"]
        canonical_dt = datetime.fromtimestamp(sample_timestamp, tz=UTC)
        result.timestamp = canonical_dt
        result.context["canonical_sample_timestamp"] = canonical_dt.isoformat()
        try:
            self.detector.primary_service.attach_observation_metadata(
                result.timestamp, input_timestamps
            )
        except Exception:
            logger.exception("event=radar.pipeline_diagnostic_metadata_failed")
        self.message_count += 1
        if result.is_anomaly:
            self.anomaly_count += 1
        return result

    def _record_metrics(self, start_time: float, result: AnomalyResult) -> None:
        """Log processing activity and anomalies."""
        # Log first message to confirm data is flowing
        if self.message_count == 1:
            logger.info(
                f"First message received and processed from {result.topic}",
                extra={
                    **self._log_context,
                    "charger_id": result.charger_id,
                    "anomaly_score": result.anomaly_score,
                },
            )

        # Log all anomalies
        if result.is_anomaly:
            alignment_context = (result.context or {}).get("alignment", {})
            sensor_ages = alignment_context.get("sensor_ages", {})
            logger.log(
                logging.WARNING
                if result.severity in ["high", "critical"]
                else logging.DEBUG,
                "event=radar.anomaly_detected score=%.3f severity=%s charger=%s",
                result.anomaly_score,
                result.severity,
                result.charger_id,
                extra={
                    **self._log_context,
                    "anomaly_score": result.anomaly_score,
                    "severity": result.severity,
                    "topic": result.topic,
                    "charger_id": result.charger_id,
                    "sensor_ages": sensor_ages,
                    "alignment_status": alignment_context.get("alignment_status"),
                    "canonical_sample_timestamp": (result.context or {}).get(
                        "canonical_sample_timestamp"
                    ),
                },
            )

    def _maybe_cleanup_memory(self) -> None:
        """Trigger periodic memory cleanup."""
        if self.memory_manager.should_cleanup():
            freed = self.memory_manager.force_cleanup()
            logger.debug(
                "event=radar.memory_cleanup freed_mb=%.1f",
                freed,
                extra=self._log_context,
            )

    def export_observation_watermarks(self) -> dict[str, dict[str, float]]:
        """Persist accepted observation times without retaining partial vectors."""
        return self.alignment.export_watermarks()

    def restore_observation_watermarks(
        self,
        payload: dict[str, dict[str, float]],
    ) -> None:
        """Restore rejection history while requiring new input for each vector."""
        self.alignment.restore_watermarks(payload)

    def stale_after_seconds(self) -> dict[str, float]:
        """Each reading's current limit before its last value counts as stale."""
        return self.alignment.stale_after_seconds()

    def get_metrics(self) -> dict[str, Any]:
        """Get current processing metrics."""
        return {
            "message_count": self.received_message_count,
            "processed_message_count": self.message_count,
            "anomaly_count": self.anomaly_count,
            "error_count": self.error_count,
            "anomaly_rate": self.anomaly_count / max(self.message_count, 1),
            "error_rate": self.error_count / max(self.received_message_count, 1),
            "last_alignment_status": self.last_alignment_status,
            "activity": self.activity.snapshot(),
        }
