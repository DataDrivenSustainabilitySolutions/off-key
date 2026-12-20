"""One RADAR monitor: read its readings from the telemetry log, score them,
store the evidence and checkpoint, and report health."""

import asyncio
import signal
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from off_key_core.config.logs import logger

from .admission import require_monitor_admission
from .config.config import AnomalyDetectionConfig, get_radar_config
from .config.runtime import get_radar_checkpoint_settings
from .coverage import CoverageTracker
from .database import (
    CheckpointOwnershipLost,
    DatabaseWriter,
    get_radar_async_session_factory,
)
from .detector_handle import DetectorHandle
from .detector_runtime import DetectorRuntime
from .detector_services import detector_service_class
from .execution_errors import FatalExecutionError
from .feature_validation import TelemetryFeatureValidator
from .health_monitor import HealthMonitor
from .memory import MemoryManager
from .message_processor import MessageProcessor
from .models import Reading
from .runtime_checkpoint import (
    CoverageCheckpoint,
    IncompatibleCheckpoint,
    ProcessorCheckpoint,
    RuntimeCheckpoint,
    RuntimeCheckpointCodec,
)
from .telemetry_log import LogClock, TelemetryLogReader


def started[T](component: T | None) -> T:
    """A component that start() creates; using one before then is a bug."""
    if component is None:
        raise RuntimeError("RADAR used a component before it started")
    return component


@dataclass
class RestoredRuntime:
    """Detector and processor state one start recovered, or a fresh detector."""

    service: Any
    processor: ProcessorCheckpoint | None = None
    coverage: dict = field(default_factory=dict)
    observation_watermarks: dict[str, dict[str, float]] = field(default_factory=dict)
    log_position: int | None = None
    log_watermark: datetime | None = None
    restored: bool = False


class RadarService:
    """
    Main RADAR service orchestrator

    Coordinates:
    - MQTT message subscription and processing
    - Anomaly detection pipeline
    - Database persistence
    - Health monitoring and alerts
    - Resource management
    """

    def __init__(self):
        self.config = get_radar_config()

        # Core components
        self.telemetry_log: TelemetryLogReader | None = None
        # Alignment judges each reading at the time the collector received it.
        self.log_clock = LogClock()
        self.detector: DetectorHandle | None = None
        self.database_writer: DatabaseWriter | None = None

        # Supporting components
        self.memory_manager = MemoryManager(
            max_memory_mb=self.config.memory_limit_mb, cleanup_threshold=0.8
        )
        self.feature_validator = TelemetryFeatureValidator(
            max_feature_count=self.config.max_feature_count,
            max_string_length=self.config.max_string_length,
        )

        active_target = (
            getattr(self.config, "component_graph", None) or self.config.pipeline
        )
        assert active_target is not None
        # Extracted components
        self.health_monitor = HealthMonitor(
            health_check_interval=self.config.health_check_interval,
            silence_after_seconds=self.config.silence_after_seconds,
            reading_ids={
                binding.input_key: binding.reading_id
                for binding in active_target.bindings
            },
        )
        self.message_processor: MessageProcessor | None = None
        self.coverage: CoverageTracker | None = None

        # Service state
        self.is_running = False
        self.shutdown_event = asyncio.Event()
        self._processing_lock = asyncio.Lock()
        self._detector_runtime: DetectorRuntime | None = None
        self._checkpoint_task: asyncio.Task | None = None
        self._checkpoint_codec: RuntimeCheckpointCodec | None = None
        self._checkpoint_ready = False
        self._checkpoint_phase: str | None = None
        self._checkpoint_saved_monotonic = 0.0
        self._checkpoint_received_count = 0
        self._checkpoint_gap: tuple | None = None
        self._fatal_error: Exception | None = None
        self._component_library_tmpdir: Any = None
        self.recovery_status: dict = {"storage": "none", "restored": False}

        # Logging context
        self._log_context = {"service": "radar", "component": "main"}

        logger.info("Initialized RADAR service orchestrator")

    async def start(self):
        """Start the RADAR service"""
        if self.is_running:
            logger.debug("event=radar.service_already_running")
            return

        logger.info("Starting RADAR service", extra=self._log_context)
        self.shutdown_event.clear()

        try:
            await require_monitor_admission(
                self.config.service_id, self.config.lifecycle_version
            )
            runtime = get_radar_checkpoint_settings()
            # Checkpoints live in the database; without writes RADAR starts fresh.
            if self.config.db_write_enabled:
                self._checkpoint_codec = RuntimeCheckpointCodec(
                    self.config.service_id,
                    self.config,
                    runtime.durable_checkpoint_secret_bytes,
                )
                # Durable recovery must complete before MQTT receives live input.
                await self._setup_database_writer()

            restored = await self._setup_anomaly_detection()
            self.detector = DetectorHandle(restored.service)
            self._checkpoint_ready = self._checkpoint_codec is not None
            self._detector_runtime = DetectorRuntime(
                self.detector, snapshot_interval_seconds=1.0
            )
            await self._detector_runtime.refresh()

            # One coverage ledger per start, shared by the log reader and processor.
            self.coverage = CoverageTracker()
            if restored.coverage:
                self.coverage.restore(restored.coverage)
            self.message_processor = MessageProcessor(
                detector=self.detector,
                feature_validator=self.feature_validator,
                memory_manager=self.memory_manager,
                inputs=self.config.bindings,
                timing=self.config.timing(),
                held=self.config.held_seconds,
                coverage=self.coverage,
                clock=self.log_clock,
                monotonic=self.log_clock,
            )
            if restored.processor is not None:
                self.message_processor.restore_counters(restored.processor)
            self.message_processor.restore_observation_watermarks(
                restored.observation_watermarks
            )

            await self._setup_telemetry_log(
                restored.log_position, restored.log_watermark
            )
            await self._checkpoint_if_due(force=True)
            await started(self.telemetry_log).start()
            self._checkpoint_task = asyncio.create_task(self._checkpoint_loop())

            # Start health monitoring with component references
            self.health_monitor.set_components(
                telemetry_log=self.telemetry_log,
                database_writer=self.database_writer,
                detector=self._detector_runtime,
                memory_manager=self.memory_manager,
                message_processor=self.message_processor,
                recovery_status=lambda: self.recovery_status,
            )
            await self.health_monitor.start(self.shutdown_event)

            self.is_running = True
            if self.database_writer:
                await self.database_writer.write_heartbeat(
                    self.health_monitor.build_metrics_snapshot()
                )

            logger.info(
                "RADAR service started successfully",
                extra={
                    **self._log_context,
                    "subscribed_topics": self.config.subscription_topics,
                    "model_type": self.config.model_label,
                    "db_enabled": self.config.db_write_enabled,
                },
            )

        except BaseException as e:
            logger.error(
                "event=radar.start_failed error=%s",
                str(e),
                extra=self._log_context,
                exc_info=True,
            )
            await self.stop()
            raise

    async def stop(self):
        """Stop the RADAR service"""
        has_started_components = any(
            [
                self.telemetry_log,
                self.detector,
                self.database_writer,
                self.message_processor,
            ]
        )
        if (
            not self.is_running
            and self.shutdown_event.is_set()
            and not has_started_components
        ):
            logger.debug("event=radar.service_already_stopped")
            return

        logger.info("Stopping RADAR service", extra=self._log_context)

        # Signal shutdown
        self.shutdown_event.set()
        self.is_running = False
        final_checkpoint_error = await self._stop_ingestion_and_checkpoint()

        await self._stop_component("detector_runtime", self._detector_runtime)
        await self._stop_component("detector", self.detector)
        await self._stop_component("database_writer", self.database_writer)

        self.telemetry_log = None
        self.detector = None
        self.database_writer = None
        self.message_processor = None
        self.coverage = None
        self._detector_runtime = None
        if self._component_library_tmpdir is not None:
            self._component_library_tmpdir.cleanup()
            self._component_library_tmpdir = None

        logger.info("RADAR service stopped")
        if final_checkpoint_error is not None:
            raise RuntimeError(
                "RADAR final checkpoint failed"
            ) from final_checkpoint_error

    @staticmethod
    async def _stop_component(name: str, component: Any) -> None:
        if component is None:
            return
        try:
            await component.stop()
            logger.debug("event=radar.component_stopped component=%s", name)
        except Exception as error:
            logger.error(
                "event=radar.component_stop_failed component=%s error=%s",
                name,
                str(error),
                exc_info=True,
            )

    async def _stop_ingestion_and_checkpoint(self) -> Exception | None:
        if self._checkpoint_task is not None:
            self._checkpoint_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._checkpoint_task
            self._checkpoint_task = None
        # Finish the in-flight handler before freezing the final detector state.
        await self._stop_component("health_monitor", self.health_monitor)
        await self._stop_component("telemetry_log", self.telemetry_log)
        if self._checkpoint_ready and not isinstance(
            self._fatal_error, FatalExecutionError
        ):
            try:
                async with self._processing_lock:
                    await self._checkpoint_if_due(force=True)
            except Exception as error:
                logger.exception("event=radar.final_checkpoint_failed")
                return error
        return None

    def _restore(
        self,
        codec: RuntimeCheckpointCodec,
        record: dict[str, Any],
        service_cls,
        anomaly_config: AnomalyDetectionConfig,
    ) -> RestoredRuntime | None:
        """The runtime a checkpoint holds; None when the monitor must learn again."""
        try:
            snapshot = codec.decode(record)
        except IncompatibleCheckpoint as reason:
            logger.warning("event=radar.checkpoint_set_aside reason=%s", reason)
            self.recovery_status.update(restored=False, relearning_reason=str(reason))
            return None
        if record["processed_count"] > 0 and not any(
            snapshot.observation_watermarks.values()
        ):
            raise ValueError("Managed checkpoint is missing observation replay history")
        self.recovery_status.update(
            restored_processed_count=record["processed_count"],
            restored_saved_at=record["saved_at"].isoformat(),
            restored_log_position=snapshot.log_position,
            input_recovery="log_replay",
        )
        return RestoredRuntime(
            service=service_cls.from_checkpoint_data(snapshot.detector, anomaly_config),
            processor=snapshot.processor,
            coverage=snapshot.coverage.data,
            observation_watermarks=snapshot.observation_watermarks,
            log_position=snapshot.log_position,
            log_watermark=snapshot.log_watermark,
            restored=True,
        )

    async def _setup_anomaly_detection(self) -> RestoredRuntime:
        """Restore the detector from this service's checkpoint, or start fresh."""
        logger.info("Setting up anomaly detection")

        anomaly_config = AnomalyDetectionConfig.model_validate(
            self.config.model_dump(include=set(AnomalyDetectionConfig.model_fields))
        )
        if anomaly_config.component_graph is not None and (
            anomaly_config.component_graph.library_dir is None
        ):
            import os
            import tempfile
            from pathlib import Path

            from .component_artifacts import materialize_graph_components
            from .component_detector import DEFAULT_LIBRARY_DIR

            self._component_library_tmpdir = tempfile.TemporaryDirectory(
                prefix="radar-component-lib-"
            )
            fallback = Path(
                os.environ.get("COMPONENT_LIBRARY_DIR", DEFAULT_LIBRARY_DIR)
            )
            session_factory = (
                get_radar_async_session_factory()
                if self.config.db_write_enabled
                else None
            )
            materialized_dir = await materialize_graph_components(
                anomaly_config.component_graph.graph,
                Path(self._component_library_tmpdir.name),
                session_factory=session_factory,
                fallback_dir=fallback,
                allow_unreviewed=anomaly_config.shadow,
            )
            anomaly_config = anomaly_config.model_copy(
                update={
                    "component_graph": anomaly_config.component_graph.model_copy(
                        update={"library_dir": str(materialized_dir)}
                    )
                }
            )

        service_cls = self._detector_service_class(anomaly_config)
        restored = None
        codec = self._checkpoint_codec
        if codec is not None:
            record = await started(self.database_writer).load_checkpoint(
                codec.service_id
            )
            self.recovery_status = {
                "storage": "database",
                "restored": record is not None,
            }
            if record is not None:
                restored = self._restore(codec, record, service_cls, anomaly_config)
        else:
            logger.info(
                "Database writes disabled, starting fresh", extra=self._log_context
            )
        if restored is None:
            restored = RestoredRuntime(service=service_cls(anomaly_config))

        logger.info(
            "Anomaly detection setup complete with model: "
            f"{anomaly_config.model_label} "
            f"strategy={anomaly_config.strategy_label}"
        )

        logger.info(
            "Observations use the latest value of every reading",
            extra={
                **self._log_context,
                "required_sensors": sorted(
                    binding.input_key for binding in self.config.bindings
                ),
                "timing": self.config.timing().model_dump(mode="json"),
            },
        )
        return restored

    async def _setup_database_writer(self):
        """Initialize database writer"""
        logger.info("Setting up database writer")

        self.database_writer = DatabaseWriter(
            self.config, managed_checkpoints=self._checkpoint_codec is not None
        )
        await self.database_writer.start()

        logger.info("Database writer setup complete")

    async def _setup_telemetry_log(
        self, position: int | None, watermark: datetime | None = None
    ) -> None:
        """Place the reader at the restored position, or the newest row."""
        self.telemetry_log = TelemetryLogReader(
            get_radar_async_session_factory(),
            [binding.reading_id for binding in self.config.bindings],
            clock=self.log_clock,
            coverage=self.coverage,
            poll_seconds=self.config.log_poll_seconds,
            batch_size=self.config.log_batch_size,
            max_lateness_seconds=self.config.log_max_lateness_seconds,
            out_of_order_seconds=self.config.timing().out_of_order_seconds,
        )
        self.telemetry_log.set_handler(self._handle_reading)
        await self.telemetry_log.place(position, watermark_timestamp=watermark)

    async def _handle_reading(self, reading: Reading):
        """Process one logged reading under the processing lock."""
        # Shutdown must not cancel between model advancement and evidence enqueue.
        operation = asyncio.create_task(self._process_one_reading(reading))
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            await operation
            raise

    async def _process_one_reading(self, reading: Reading):
        async with self._processing_lock:
            if self._fatal_error is not None:
                return
            await self._process_locked_reading(reading)

    async def _process_locked_reading(self, reading: Reading):
        start_time = time.time()

        try:
            if self.database_writer is not None:
                self.database_writer.raise_if_fenced()
            try:
                result = await started(self._detector_runtime).call(
                    started(self.message_processor).process, reading
                )
            finally:
                # Under the processing lock, before any checkpoint: the saved
                # position always matches the readings the state contains.
                if reading.log_seq is not None:
                    started(self.telemetry_log).record_processed(
                        reading.log_seq, reading.received_at
                    )

            if result:
                # Record processing time in health monitor
                self.health_monitor.record_processing_time(time.time() - start_time)

                # Write results to database if needed
                if self.database_writer and result.should_persist:
                    await self.database_writer.write_result(result)
            await self._checkpoint_if_due()

        except FatalExecutionError as error:
            await self._fail_execution(error)
        except Exception as e:
            logger.error(
                "event=radar.message_processing_failed reading_id=%s error=%s",
                reading.reading_id,
                e,
                exc_info=True,
            )
            if self._checkpoint_codec is not None:
                self._fatal_error = e
                self.shutdown_event.set()

    async def _fail_execution(self, error: FatalExecutionError) -> None:
        """Quarantine uncertain state before any asynchronous cleanup or I/O."""
        self._fatal_error = error
        self._checkpoint_ready = False
        if self.health_monitor is not None:
            self.health_monitor.suspend_publication()
        logger.error("event=radar.execution_state_uncertain error=%s", error)
        if (
            self.database_writer is not None
            and self.database_writer.managed_checkpoints
        ):
            diagnostics = None
            coverage = None
            try:
                if self._detector_runtime is not None:
                    diagnostics = (
                        self._detector_runtime.get_health_info()
                        .get("primary_service_stats", {})
                        .get("pipeline_state")
                    )
                if self.coverage is not None:
                    coverage = self.coverage.snapshot_json()
            except Exception:
                logger.exception("event=radar.final_failure_diagnostics_failed")
            events = (
                self.health_monitor.run_events.drain()
                if self.health_monitor is not None
                else []
            )
            await self._persist_execution_failure(error, diagnostics, coverage, events)
        self.shutdown_event.set()

    async def _persist_execution_failure(
        self, error, diagnostics, coverage, events=None
    ):
        # A transient outage must not turn a known fatal execution into an
        # ordinary Swarm restart before its durable admission fence is stored.
        # Explicit operator shutdown can still terminate this quarantined worker.
        settings = get_radar_checkpoint_settings()
        while not self.shutdown_event.is_set():
            try:
                async with asyncio.timeout(settings.RADAR_CHECKPOINT_TIMEOUT_SECONDS):
                    await started(self.database_writer).fail_pipeline_run(
                        str(error),
                        diagnostics=diagnostics,
                        coverage=coverage,
                        events=events,
                    )
                return
            except CheckpointOwnershipLost:
                return  # A successor already owns the signed-state generation.
            except Exception:
                logger.exception("event=radar.execution_failure_persistence_retry")
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self.shutdown_event.wait(),
                    settings.RADAR_FATAL_PERSIST_RETRY_SECONDS,
                )

    @staticmethod
    def _detector_service_class(config):
        return detector_service_class(config)

    def _checkpoint_due(
        self, *, force: bool
    ) -> tuple[bool, str, tuple[int, int, str | None]]:
        primary = started(self.detector).primary_service
        phase = primary.checkpoint_phase()
        gap = started(self.coverage).gap_signature()
        if force or phase != self._checkpoint_phase or gap != self._checkpoint_gap:
            return True, phase, gap
        if (
            primary.processed_count - primary.last_checkpoint
            >= self.config.checkpoint_interval
        ):
            return True, phase, gap
        runtime = get_radar_checkpoint_settings()
        time_due = (
            time.monotonic() - self._checkpoint_saved_monotonic
            >= runtime.RADAR_CHECKPOINT_MAX_INTERVAL_SECONDS
        ) and (
            primary.processed_count != primary.last_checkpoint
            or started(self.message_processor).received_message_count
            != self._checkpoint_received_count
        )
        return time_due, phase, gap

    async def _checkpoint_if_due(
        self, *, force: bool = False, refresh_background: bool = False
    ) -> None:
        if (
            self._checkpoint_codec is None
            or not self._checkpoint_ready
            or isinstance(self._fatal_error, FatalExecutionError)
        ):
            return
        started(self.database_writer).raise_if_fenced()
        if not force and not refresh_background:
            needed, _, _ = self._checkpoint_due(force=False)
            if not needed:
                return
        captured = await started(self._detector_runtime).call(
            self._freeze_checkpoint, force
        )
        if captured is None:
            return
        checkpoint, processor, phase, gap = captured
        async with asyncio.timeout(
            get_radar_checkpoint_settings().RADAR_CHECKPOINT_TIMEOUT_SECONDS
        ):
            await started(self.database_writer).commit_checkpoint(checkpoint)
        # All model operations are serialized under _processing_lock. The model
        # executor is idle while this durable progress marker is published.
        started(self.detector).primary_service.last_checkpoint = checkpoint[
            "processed_count"
        ]
        self._checkpoint_phase = phase
        self._checkpoint_gap = gap
        self._checkpoint_saved_monotonic = time.monotonic()
        self._checkpoint_received_count = processor.received_message_count
        self.recovery_status.update(
            saved_processed_count=checkpoint["processed_count"],
            saved_at=checkpoint["saved_at"].isoformat(),
            saved_log_position=started(self.telemetry_log).position,
            input_recovery="log_replay",
        )

    def _freeze_checkpoint(self, force: bool):
        """Run model refresh and byte serialization on the serial model owner."""
        codec = self._checkpoint_codec
        primary = started(self.detector).primary_service
        primary.refresh_background_state()
        needed, phase, gap = self._checkpoint_due(force=force)
        if not needed:
            return None
        state = primary.export_checkpoint()
        coverage_state = started(self.coverage).snapshot_json()
        processor = started(self.message_processor).export_counters()
        checkpoint = started(codec).encode(
            RuntimeCheckpoint(
                detector=state,
                processor=processor,
                coverage=CoverageCheckpoint(data=coverage_state),
                observation_watermarks=started(
                    self.message_processor
                ).export_observation_watermarks(),
                log_position=started(self.telemetry_log).processed_position(),
                log_watermark=started(self.telemetry_log).processed_watermark(),
            )
        )
        return checkpoint, processor, phase, gap

    async def _checkpoint_loop(self) -> None:
        """Persist background fit transitions even when no new input arrives."""
        try:
            while not self.shutdown_event.is_set():
                await asyncio.sleep(min(self.config.health_check_interval, 5.0))
                async with self._processing_lock:
                    if self._checkpoint_codec is not None:
                        await self._checkpoint_if_due(refresh_background=True)
                    elif self._detector_runtime is not None:
                        await self._detector_runtime.refresh()
        except FatalExecutionError as error:
            await self._fail_execution(error)
        except Exception as error:
            self._fatal_error = error
            self.shutdown_event.set()
            logger.exception("event=radar.checkpoint_loop_failed")

    async def run(self):
        """Run the RADAR service with signal handling"""

        # Set up signal handlers
        def signal_handler(signum, frame):
            logger.info(f"Received signal {signum}, initiating graceful shutdown")
            self.shutdown_event.set()

        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)

        try:
            # Start the service
            await self.start()

            # Keep running until shutdown
            await self.shutdown_event.wait()
            if self._fatal_error is not None:
                raise RuntimeError(
                    "RADAR stopped after a managed persistence failure"
                ) from self._fatal_error

        except Exception as e:
            logger.error(f"Unexpected error in RADAR service: {e}", exc_info=True)
            raise
        finally:
            # Ensure cleanup
            await self.stop()


# Global service instance
_radar_service: RadarService | None = None


def get_radar_service() -> RadarService:
    """Get the global RADAR service instance"""
    global _radar_service
    if _radar_service is None:
        _radar_service = RadarService()
    return _radar_service
