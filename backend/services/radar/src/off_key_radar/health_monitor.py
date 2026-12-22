"""
Health Monitor for RADAR Service

Monitors service health and provides metrics collection.
"""

import asyncio
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from off_key_core.config.logging import get_logging_settings
from off_key_core.config.logs import logger
from off_key_core.schemas.radar import (
    RadarActivityStatus,
    RadarCoverageStatus,
    RadarOperationalStage,
    RadarOperationalStatus,
    RadarRecoveryStatus,
)

from .activity import evaluate_activity
from .models import HealthStatus
from .run_events import RunEventRecorder
from .silence import SilenceAlarms


class HealthMonitor:
    """
    Health monitoring component for RADAR service.

    Responsibilities:
    - Periodic health checks
    - Metrics collection and aggregation
    - Alert generation
    - Health status reporting
    """

    def __init__(
        self,
        health_check_interval: float = 30.0,
        max_processing_times: int = 1000,
        silence_after_seconds: dict[str, float] | None = None,
        reading_ids: Mapping[str, str] | None = None,
    ):
        """
        Initialize health monitor.

        Args:
            health_check_interval: Seconds between health checks
            max_processing_times: Max processing times to track
            silence_after_seconds: Configured silence limits by input key
            reading_ids: The catalogue reading behind each input key
        """
        self.health_check_interval = health_check_interval
        self.processing_times: deque[float] = deque(maxlen=max_processing_times)

        # Service state
        # Monotonic, so a clock adjustment cannot skew uptime or throughput.
        self.started_monotonic: float | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._health_check_task: asyncio.Task | None = None

        # Component references (set via set_components)
        self._telemetry_log = None
        self._database_writer = None
        self._detector = None
        self._memory_manager = None
        self._message_processor = None
        self._recovery_status: Callable[[], dict[str, Any]] | None = None
        self._publication_suspended = False

        self.run_events = RunEventRecorder()
        self.silence = SilenceAlarms(reading_ids or {}, silence_after_seconds)
        self._activity: RadarActivityStatus | None = None
        self._activity_snapshot: dict[str, Any] | None = None
        self._started_at_utc: datetime | None = None

        self._log_context = {"component": "health_monitor"}
        logging_settings = get_logging_settings()
        self._summary_interval_seconds = logging_settings.LOG_HEARTBEAT_INTERVAL_SECONDS
        self._last_summary_log = 0.0

    def set_components(
        self,
        telemetry_log=None,
        database_writer=None,
        detector=None,
        memory_manager=None,
        message_processor=None,
        recovery_status: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        """
        Set references to components for health checking.

        Args:
            telemetry_log: Reader of the monitor's telemetry log
            database_writer: Database writer component
            detector: Anomaly detector component
            memory_manager: Memory manager component
            message_processor: Message processor component
        """
        self._telemetry_log = telemetry_log
        self._database_writer = database_writer
        self._detector = detector
        self._memory_manager = memory_manager
        self._message_processor = message_processor
        self._recovery_status = recovery_status

    async def start(self, shutdown_event: asyncio.Event) -> None:
        """
        Start health monitoring.

        Args:
            shutdown_event: Event signaling service shutdown
        """
        self.started_monotonic = time.monotonic()
        self._started_at_utc = datetime.now(UTC)
        self._shutdown_event = shutdown_event
        self._health_check_task = asyncio.create_task(self._monitor_loop())
        logger.info("Health monitor started", extra=self._log_context)

    async def stop(self) -> None:
        """Stop health monitoring."""
        if self._health_check_task:
            self._health_check_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._health_check_task
        logger.info("Health monitor stopped", extra=self._log_context)

    async def _monitor_loop(self) -> None:
        """Main monitoring loop."""
        try:
            while self._shutdown_event and not self._shutdown_event.is_set():
                try:
                    await asyncio.wait_for(
                        self._shutdown_event.wait(),
                        timeout=self.health_check_interval,
                    )
                    break  # Shutdown event was set
                except TimeoutError:
                    await self._perform_health_check()
        except asyncio.CancelledError:
            logger.debug(
                "event=radar.health_monitor_cancelled", extra=self._log_context
            )
        except Exception as e:
            logger.error(
                "event=radar.health_monitor_error error=%s",
                str(e),
                extra=self._log_context,
                exc_info=True,
            )

    def suspend_publication(self) -> None:
        """Publish no further heartbeat once execution state is uncertain."""
        self._publication_suspended = True

    async def _perform_health_check(self) -> None:
        """Perform comprehensive health check."""
        if self._publication_suspended:
            return
        try:
            status = self.get_health_status()

            # Log based on status
            if status.status in ["degraded", "failed"]:
                logger.warning(
                    "event=radar.health_degraded status=%s alerts=%s",
                    status.status,
                    ",".join(status.active_alerts),
                    extra=self._log_context,
                )
            else:
                self._maybe_log_healthy_summary(status)

            snapshot = self.build_metrics_snapshot(status)
            detector_stats = (status.components.get("anomaly_detector") or {}).get(
                "primary_service_stats"
            ) or {}
            self.run_events.observe(
                snapshot.get("operational_status"),
                detector_stats,
                started_at=self._started_at_utc,
            )

            # Write metrics if database writer is available
            if self._database_writer:
                events = self.run_events.pending()
                silences = self.silence.due(
                    self._activity,
                    self._activity_snapshot,
                    service_id=self._database_writer.service_id or "",
                )
                stored = await self._database_writer.write_heartbeat(
                    {**snapshot, "run_events": events, "silence_alarms": silences}
                )
                if stored:
                    self.run_events.acknowledge(len(events))
                    self.silence.raised(silences)

        except Exception as e:
            logger.error(
                "event=radar.health_check_failed error=%s",
                str(e),
                extra=self._log_context,
                exc_info=True,
            )

    def build_metrics_snapshot(
        self, status: HealthStatus | None = None
    ) -> dict[str, Any]:
        """Build the current metrics payload for persistence."""
        return self._build_metrics_dict(status or self.get_health_status())

    def _build_metrics_dict(self, status: HealthStatus) -> dict[str, Any]:
        """Build metrics dictionary for persistence."""
        metrics = status.metrics

        return {
            "total_messages_processed": metrics.get("processed_message_count", 0),
            "total_anomalies_detected": metrics.get("anomaly_count", 0),
            "anomaly_rate": metrics.get("anomaly_rate", 0),
            "avg_processing_time_ms": metrics.get("avg_processing_time_ms", 0),
            "throughput_per_second": metrics.get("throughput_per_second", 0),
            "memory_usage_mb": metrics.get("memory_usage_mb", 0),
            "error_count": metrics.get("error_count", 0),
            "error_rate": metrics.get("error_rate", 0),
            "service_status": status.status,
            "active_alerts": status.active_alerts,
            "operational_status": metrics.get("operational_status"),
        }

    def record_processing_time(self, processing_time: float) -> None:
        """Record a message processing time."""
        self.processing_times.append(processing_time)

    def _calculate_avg_processing_time(self) -> float:
        """Calculate average processing time in milliseconds."""
        if not self.processing_times:
            return 0.0
        return sum(self.processing_times) / len(self.processing_times) * 1000

    def _calculate_throughput(self, message_count: int) -> float:
        """Calculate messages per second throughput."""
        uptime = self._uptime_seconds()
        if uptime <= 0:
            return 0.0
        return message_count / uptime

    def _collect_component_health(self) -> dict[str, Any]:
        """Collect health payloads from the configured runtime components."""
        components: dict[str, Any] = {}
        if self._telemetry_log:
            components["telemetry_log"] = self._telemetry_log.get_health_status()
        if self._database_writer:
            components["database_writer"] = self._database_writer.get_health_status()
        if self._detector:
            components["anomaly_detector"] = self._detector.get_health_info()
        return components

    def _collect_active_alerts(
        self,
        components: dict[str, Any],
        processor_metrics: dict[str, Any],
        memory_usage: float,
        activity: RadarActivityStatus | None = None,
    ) -> list[str]:
        """Reduce component and resource health into stable alert identifiers."""
        alerts: list[str] = []
        input_health = components.get("telemetry_log")
        if (
            input_health
            and input_health.get("status") != "healthy"
            and input_health.get("reason") != "coverage_gap"
        ):
            alerts.append(f"input_{input_health.get('reason', 'unknown')}")
        coverage = RadarCoverageStatus.model_validate(
            (input_health or {}).get("coverage", {})
        )
        if coverage.has_gaps:
            alerts.append("monitoring_coverage_gap")

        database_health = components.get("database_writer")
        if database_health and database_health.get("status") not in {
            "healthy",
            "disabled",
        }:
            alerts.append(f"database_{database_health.get('reason', 'unknown')}")

        detector_health = components.get("anomaly_detector")
        if detector_health and detector_health.get("state") != "healthy":
            alerts.append(f"detector_{detector_health.get('state')}")

        if (
            self._memory_manager
            and memory_usage > self._memory_manager.max_memory_mb * 0.9
        ):
            alerts.append("high_memory_usage")
        if processor_metrics.get("error_rate", 0) > 0.1:
            alerts.append("high_error_rate")
        if activity is not None:
            alerts.extend(
                alert
                for active, alert in (
                    (activity.inputs_stalled, "stale_monitoring_inputs"),
                    (activity.inference_stalled, "inference_stalled"),
                    (activity.persistence_stalled, "persistence_stalled"),
                )
                if active
            )
        return alerts

    def _uptime_seconds(self) -> float:
        if self.started_monotonic is None:
            return 0.0
        return time.monotonic() - self.started_monotonic

    def _build_health_metrics(
        self,
        *,
        service_status: str,
        components: dict[str, Any],
        processor_metrics: dict[str, Any],
        memory_usage: float,
        uptime: float,
        activity: RadarActivityStatus | None = None,
        active_alerts: list[str] | None = None,
    ) -> dict[str, Any]:
        """Build the health response metrics from one consistent snapshot."""
        message_count = int(processor_metrics.get("message_count", 0) or 0)
        processed_count = int(
            processor_metrics.get("processed_message_count", message_count) or 0
        )
        recovery = (
            RadarRecoveryStatus.model_validate(self._recovery_status() or {})
            if self._recovery_status
            else None
        )
        metrics = {
            "uptime_seconds": uptime,
            "message_count": message_count,
            "processed_message_count": processed_count,
            "anomaly_count": processor_metrics.get("anomaly_count", 0),
            "anomaly_rate": processor_metrics.get("anomaly_rate", 0),
            "error_count": processor_metrics.get("error_count", 0),
            "error_rate": processor_metrics.get("error_rate", 0),
            "last_alignment_status": processor_metrics.get("last_alignment_status"),
            "avg_processing_time_ms": self._calculate_avg_processing_time(),
            "throughput_per_second": self._calculate_throughput(processed_count),
            "memory_usage_mb": memory_usage,
            "recovery": recovery.model_dump(mode="json", exclude_none=True)
            if recovery
            else None,
            "activity": activity.model_dump(mode="json", exclude_none=True)
            if activity
            else None,
        }
        metrics["operational_status"] = self._build_operational_status(
            service_status=service_status,
            components=components,
            processor_metrics=processor_metrics,
            recovery=recovery,
            activity=activity,
            active_alerts=active_alerts or [],
        )
        return metrics

    def get_health_status(self) -> HealthStatus:
        """Get comprehensive health status."""
        components = self._collect_component_health()
        processor_metrics = (
            self._message_processor.get_metrics() if self._message_processor else {}
        )
        memory_usage = (
            self._memory_manager.get_memory_usage() if self._memory_manager else 0.0
        )
        detector_stats = (components.get("anomaly_detector") or {}).get(
            "primary_service_stats", {}
        ) or {}
        processed_count = int(
            processor_metrics.get(
                "processed_message_count", processor_metrics.get("message_count", 0)
            )
            or 0
        )
        inference_expected = (
            (
                detector_stats.get("strategy") == "static_baseline"
                and detector_stats.get("state") == "ready"
            )
            or (
                detector_stats.get("strategy") == "adaptive_stream"
                and detector_stats.get("state") == "operational"
            )
            or (
                detector_stats.get("strategy") == "component_graph"
                and processed_count > 0
                and (
                    detector_stats.get("state") == "operational"
                    or detector_stats.get("phase") == "operational"
                )
            )
        )
        self._activity_snapshot = processor_metrics.get("activity")
        activity = evaluate_activity(
            self._activity_snapshot,
            stale_after_seconds=(
                self._message_processor.stale_after_seconds()
                if self._message_processor
                else {}
            ),
            inference_expected=inference_expected,
            database_health=components.get("database_writer", {}) or {},
        )
        self._activity = activity
        active_alerts = self._collect_active_alerts(
            components,
            processor_metrics,
            memory_usage,
            activity,
        )

        if self.started_monotonic is None:
            status = "failed"
        elif active_alerts:
            status = "degraded"
        else:
            status = "healthy"

        uptime = self._uptime_seconds()
        metrics = self._build_health_metrics(
            service_status=status,
            components=components,
            processor_metrics=processor_metrics,
            memory_usage=memory_usage,
            uptime=uptime,
            activity=activity,
            active_alerts=active_alerts,
        )

        return HealthStatus(
            status=status,
            timestamp=datetime.now(UTC),
            components=components,
            metrics=metrics,
            active_alerts=active_alerts,
            uptime_seconds=uptime,
        )

    def _build_operational_status(
        self,
        *,
        service_status: str,
        components: dict[str, Any],
        processor_metrics: dict[str, Any],
        recovery: RadarRecoveryStatus | None = None,
        activity: RadarActivityStatus | None = None,
        active_alerts: list[str] | None = None,
    ) -> dict[str, Any]:
        detector_health = components.get("anomaly_detector", {}) or {}
        detector_stats = detector_health.get("primary_service_stats", {}) or {}
        message_count = int(processor_metrics.get("message_count", 0) or 0)
        processed_count = int(
            processor_metrics.get("processed_message_count", message_count) or 0
        )
        last_alignment_status = processor_metrics.get("last_alignment_status")
        coverage = RadarCoverageStatus.model_validate(
            (components.get("telemetry_log") or {}).get("coverage", {})
        )

        stage: RadarOperationalStage = "waiting_for_data"
        detail = None
        progress = None
        error = detector_stats.get("training_error")

        detector_state = detector_health.get("state")
        if service_status == "failed" or detector_state == "failed":
            stage = "failed"
            detail = "RADAR runtime failed"
        elif detector_stats.get("state") == "failed":
            stage = "failed"
            detail = (
                "Adaptive stream detector failed"
                if detector_stats.get("strategy") == "adaptive_stream"
                else "Static baseline training failed"
            )
        elif processed_count <= 0:
            stage = "waiting_for_data"
            detail = (
                "Waiting for every reading to report"
                if last_alignment_status
                in {"missing_reading", "waiting_for_reading", "stale_reading"}
                else "Waiting for telemetry"
            )
        else:
            stage, detail, progress = self._running_stage(detector_stats)

        if stage != "failed":
            if (
                activity is not None
                and stage == "operational"
                and activity.last_inference_at is None
            ):
                stage = "waiting_for_data"
                detail = "Waiting for first inference in this runtime"
            non_input_alerts = [
                alert
                for alert in (active_alerts or ())
                if alert not in {"stale_monitoring_inputs", "inference_stalled"}
            ]
            if activity is not None and activity.persistence_stalled:
                stage = "degraded"
                detail = (
                    "Monitoring evidence has not been persisted within its time budget"
                )
            elif non_input_alerts or detector_state == "degraded":
                stage = "degraded"
                detail = (
                    "Monitoring coverage has gaps; "
                    "historical observations cannot be replayed"
                    if coverage.has_gaps
                    else "RADAR runtime is degraded"
                )
            else:
                activity_detail = self._activity_degradation_detail(activity)
                if activity_detail is not None:
                    stage = "degraded"
                    detail = activity_detail
                elif service_status == "degraded":
                    stage = "degraded"
                    detail = "RADAR runtime is degraded"

        return RadarOperationalStatus(
            stage=stage,
            detail=detail,
            progress=progress,
            message_count=message_count,
            processed_message_count=processed_count,
            last_alignment_status=last_alignment_status,
            error=error,
            updated_at=datetime.now(UTC),
            is_stale=False,
            coverage=coverage,
            log_lag_seconds=(components.get("telemetry_log") or {}).get("lag_seconds"),
            recovery=recovery,
            activity=activity,
            pipeline_state=detector_stats.get("pipeline_state"),
        ).model_dump(mode="json", exclude_none=True)

    @staticmethod
    def _activity_degradation_detail(
        activity: RadarActivityStatus | None,
    ) -> str | None:
        if activity is None:
            return None
        if activity.inputs_stalled:
            # The activity names the inputs; their recorded keys stay inside.
            if activity.stale_sensors:
                return "Monitored inputs are stale"
            return "Monitored inputs are missing"
        if activity.inference_stalled:
            return "No successful inference while every reading was current"
        if activity.persistence_stalled:
            return "Monitoring evidence has not been persisted within its time budget"
        return None

    @classmethod
    def _running_stage(
        cls, detector_stats: dict[str, Any]
    ) -> tuple[RadarOperationalStage, str | None, dict[str, int] | None]:
        """Preparing comes first; then each strategy has its own learning phases."""
        preparing = cls._preparing_stage(detector_stats)
        if preparing is not None:
            return preparing
        strategy = detector_stats.get("strategy")
        if strategy == "static_baseline":
            return cls._static_operational_stage(detector_stats)
        if strategy == "adaptive_stream":
            return cls._adaptive_operational_stage(detector_stats)
        return "operational", None, None

    @staticmethod
    def _preparing_stage(
        detector_stats: dict[str, Any],
    ) -> tuple[RadarOperationalStage, str | None, dict[str, int]] | None:
        """While Prepare steps fill their windows, nothing reaches the learner."""
        preparation = detector_stats.get("preparation")
        if not isinstance(preparation, dict) or preparation.get("ready", True):
            return None
        current = int(preparation.get("observed", 0) or 0)
        target = max(int(preparation.get("required", 1) or 1), 1)
        return (
            "collecting_training",
            f"{current}/{target} observations prepared",
            {"current": current, "target": target},
        )

    @staticmethod
    def _static_operational_stage(
        detector_stats: dict[str, Any],
    ) -> tuple[RadarOperationalStage, str | None, dict[str, int] | None]:
        state = detector_stats.get("state")
        if state == "collecting":
            current = int(detector_stats.get("training_collected_samples", 0) or 0)
            target = int(detector_stats.get("training_window_size", 1) or 1)
            return (
                "collecting_training",
                f"{current}/{target} training samples",
                {"current": current, "target": max(target, 1)},
            )
        if state == "calibrating":
            current = int(detector_stats.get("calibration_collected_samples", 0) or 0)
            target = int(detector_stats.get("calibration_window_size", 1) or 1)
            return (
                "collecting_calibration",
                f"{current}/{target} calibration samples",
                {"current": current, "target": max(target, 1)},
            )
        if state == "training":
            return "training", "Fitting static baseline", None
        if state == "ready":
            return "operational", None, None
        return "waiting_for_data", "Waiting for detector state", None

    @staticmethod
    def _adaptive_operational_stage(
        detector_stats: dict[str, Any],
    ) -> tuple[RadarOperationalStage, str | None, dict[str, int] | None]:
        state = detector_stats.get("state")
        if state == "warmup":
            current = int(detector_stats.get("warmup_count", 0) or 0)
            target = int(detector_stats.get("training_window_size", 1) or 1)
            return (
                "collecting_training",
                f"{current}/{target} warm-up samples",
                {"current": current, "target": max(target, 1)},
            )
        if state == "calibrating":
            current = int(detector_stats.get("calibration_count", 0) or 0)
            target = int(detector_stats.get("calibration_window_size", 1) or 1)
            return (
                "collecting_calibration",
                f"{current}/{target} calibration scores",
                {"current": current, "target": max(target, 1)},
            )
        if state == "fitting":
            return "training", "Fitting the detectors that learn once", None
        if state == "operational":
            return "operational", None, None
        return "waiting_for_data", "Waiting for adaptive detector state", None

    def _maybe_log_healthy_summary(self, status: HealthStatus) -> None:
        now = time.time()
        if now - self._last_summary_log < self._summary_interval_seconds:
            return

        metrics = status.metrics
        logger.info(
            (
                "event=radar.health_summary status=%s message_count=%s "
                "anomaly_rate=%.4f error_rate=%.4f throughput=%.2f "
                "memory_mb=%.2f"
            ),
            status.status,
            metrics.get("message_count", 0),
            metrics.get("anomaly_rate", 0.0),
            metrics.get("error_rate", 0.0),
            metrics.get("throughput_per_second", 0.0),
            metrics.get("memory_usage_mb", 0.0),
            extra=self._log_context,
        )
        self._last_summary_log = now
