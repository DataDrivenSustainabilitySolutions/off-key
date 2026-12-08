import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_mqtt_radar import service as radar_service_module
from off_key_mqtt_radar.database import DatabaseWriter
from off_key_mqtt_radar.execution_errors import FatalExecutionError
from off_key_mqtt_radar.health_monitor import HealthMonitor
from off_key_mqtt_radar.service import RadarService


class _FakeMessageProcessor:
    def __init__(self, metrics):
        self.metrics = metrics

    def get_metrics(self):
        return self.metrics

    def stale_after_seconds(self):
        return {}


class _FakeDetector:
    def __init__(self, stats, state="healthy"):
        self.stats = stats
        self.state = state

    def get_health_info(self):
        return {
            "state": self.state,
            "primary_service_stats": self.stats,
        }


def _radar_service(monkeypatch) -> RadarService:
    config = SimpleNamespace(
        memory_limit_mb=500,
        max_feature_count=100,
        max_string_length=1000,
        health_check_interval=30.0,
        silence_after_seconds={},
        pipeline=SimpleNamespace(bindings=[]),
        sensor_freshness_seconds=30.0,
        observation_max_age_seconds=30.0,
        observation_future_tolerance_seconds=5.0,
        alignment_max_skew_seconds=5.0,
    )
    monkeypatch.setattr(
        radar_service_module,
        "get_radar_config",
        lambda: config,
    )
    return RadarService()


@pytest.mark.asyncio
async def test_radar_service_run_reraises_startup_failure(monkeypatch):
    radar_service = _radar_service(monkeypatch)
    radar_service.start = AsyncMock(side_effect=RuntimeError("startup failed"))
    radar_service.stop = AsyncMock()

    monkeypatch.setattr(radar_service_module.signal, "signal", lambda *args: None)

    with pytest.raises(RuntimeError, match="startup failed"):
        await radar_service.run()

    radar_service.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_radar_service_stop_cleans_up_partially_started_components(
    monkeypatch,
):
    radar_service = _radar_service(monkeypatch)
    stopped = []

    def component(name, error=None):
        async def stop():
            stopped.append(name)
            if error is not None:
                raise error

        return SimpleNamespace(stop=stop)

    radar_service.health_monitor = component("health_monitor")
    radar_service.telemetry_log = component("telemetry_log", RuntimeError("log"))
    radar_service.database_writer = component("database_writer")

    await radar_service.stop()

    # Ingestion stops first; a failing component does not skip the rest.
    assert stopped == ["health_monitor", "telemetry_log", "database_writer"]
    assert radar_service.telemetry_log is None
    assert radar_service.database_writer is None


@pytest.mark.asyncio
async def test_a_cancelled_reading_handler_finishes_processing_before_reraising(
    monkeypatch,
):
    """Shutdown must not interrupt a reading between model update and evidence."""
    radar_service = _radar_service(monkeypatch)
    started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def process(reading):
        started.set()
        await release.wait()
        finished.set()

    radar_service._process_one_reading = process
    handler = asyncio.create_task(radar_service._handle_reading(object()))
    await started.wait()

    handler.cancel()
    await asyncio.sleep(0)
    assert not handler.done()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await handler
    assert finished.is_set()


@pytest.mark.parametrize(
    ("static_state", "expected_stage", "expected_progress"),
    [
        ("collecting", "collecting_training", {"current": 3, "target": 10}),
        ("calibrating", "collecting_calibration", {"current": 2, "target": 4}),
        ("training", "training", None),
        ("ready", "operational", None),
        ("failed", "failed", None),
    ],
)
def test_static_detector_operational_stage_mapping(
    static_state,
    expected_stage,
    expected_progress,
):
    monitor = HealthMonitor()
    monitor.started_monotonic = time.monotonic()
    monitor.set_components(
        detector=_FakeDetector(
            {
                "strategy": "static_baseline",
                "state": static_state,
                "training_collected_samples": 3,
                "training_window_size": 10,
                "calibration_collected_samples": 2,
                "calibration_window_size": 4,
            }
        ),
        message_processor=_FakeMessageProcessor(
            {
                "message_count": 5,
                "processed_message_count": 5,
                "last_alignment_status": "aligned",
            }
        ),
    )

    operational = monitor.get_health_status().metrics["operational_status"]

    assert operational["stage"] == expected_stage
    assert operational.get("progress") == expected_progress
    assert operational["message_count"] == 5
    assert operational["processed_message_count"] == 5
    assert operational["last_alignment_status"] == "aligned"
    assert operational["is_stale"] is False


@pytest.mark.parametrize(
    ("adaptive_state", "expected_stage", "expected_progress"),
    [
        ("warmup", "collecting_training", {"current": 3, "target": 10}),
        ("calibrating", "collecting_calibration", {"current": 2, "target": 4}),
        ("operational", "operational", None),
        ("failed", "failed", None),
    ],
)
def test_adaptive_detector_operational_stage_mapping(
    adaptive_state,
    expected_stage,
    expected_progress,
):
    monitor = HealthMonitor()
    monitor.started_monotonic = time.monotonic()
    monitor.set_components(
        detector=_FakeDetector(
            {
                "strategy": "adaptive_stream",
                "state": adaptive_state,
                "warmup_count": 3,
                "training_window_size": 10,
                "calibration_count": 2,
                "calibration_window_size": 4,
            }
        ),
        message_processor=_FakeMessageProcessor(
            {"message_count": 5, "processed_message_count": 5}
        ),
    )

    operational = monitor.get_health_status().metrics["operational_status"]

    assert operational["stage"] == expected_stage
    assert operational.get("progress") == expected_progress
    if adaptive_state == "failed":
        assert operational["detail"] == "Adaptive stream detector failed"


def test_health_status_uses_one_metric_snapshot_and_reduces_alerts():
    monitor = HealthMonitor()
    monitor.started_monotonic = time.monotonic()
    message_processor = MagicMock()
    message_processor.get_metrics.return_value = {
        "message_count": 10,
        "processed_message_count": 8,
        "anomaly_count": 2,
        "anomaly_rate": 0.2,
        "error_count": 2,
        "error_rate": 0.2,
    }
    monitor.set_components(
        telemetry_log=SimpleNamespace(
            get_health_status=lambda: {
                "status": "unhealthy",
                "reason": "log_unavailable",
            }
        ),
        database_writer=SimpleNamespace(
            get_health_status=lambda: {"status": "disabled"}
        ),
        detector=_FakeDetector({}, state="degraded"),
        memory_manager=SimpleNamespace(
            max_memory_mb=100,
            get_memory_usage=lambda: 95.0,
        ),
        message_processor=message_processor,
    )

    status = monitor.get_health_status()

    assert status.status == "degraded"
    assert status.active_alerts == [
        "input_log_unavailable",
        "detector_degraded",
        "high_memory_usage",
        "high_error_rate",
    ]
    assert status.metrics["processed_message_count"] == 8
    assert status.metrics["memory_usage_mb"] == 95.0
    message_processor.get_metrics.assert_called_once()

    snapshot = monitor.build_metrics_snapshot(status)
    assert snapshot["total_messages_processed"] == 8
    assert snapshot["total_anomalies_detected"] == 2
    message_processor.get_metrics.assert_called_once()


@pytest.mark.asyncio
async def test_health_monitor_ends_on_shutdown_signal_without_a_final_check():
    monitor = HealthMonitor(health_check_interval=60)
    monitor._perform_health_check = AsyncMock()
    shutdown = asyncio.Event()
    await monitor.start(shutdown)
    await asyncio.sleep(0)

    shutdown.set()
    try:
        # asyncio.wait does not cancel on timeout; the loop swallows cancellation.
        done, _ = await asyncio.wait({monitor._health_check_task}, timeout=1)
        assert done == {monitor._health_check_task}
        monitor._perform_health_check.assert_not_awaited()
    finally:
        await monitor.stop()


@pytest.mark.asyncio
async def test_database_writer_updates_service_operational_status(monkeypatch):
    class _Session:
        def __init__(self):
            self.executed = []
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def add(self, _model):
            return None

        async def execute(self, statement, params=None):
            self.executed.append((str(statement), params or {}))
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            self.committed = True

    session = _Session()
    writer = DatabaseWriter(
        SimpleNamespace(db_write_enabled=True),
        session_factory=lambda: session,
        service_id="svc-1",
    )

    await writer.write_heartbeat(
        {
            "total_messages_processed": 2,
            "service_status": "healthy",
            "operational_status": {
                "stage": "operational",
                "message_count": 3,
                "processed_message_count": 2,
                "last_alignment_status": "aligned",
                "is_stale": False,
            },
        }
    )

    update = next(
        (
            params
            for statement, params in session.executed
            if "UPDATE services" in statement
        ),
        None,
    )
    assert update is not None
    assert update["service_id"] == "svc-1"
    assert update["stage"] == "operational"
    assert json.loads(update["status_payload"])["processed_message_count"] == 2
    assert session.committed is True


@pytest.mark.asyncio
async def test_failed_execution_stops_health_publication_without_errors(
    caplog, monkeypatch
):
    """Quarantine publishes no heartbeat and leaves a valid recovery status."""
    radar_service = _radar_service(monkeypatch)
    writer = SimpleNamespace(
        write_heartbeat=AsyncMock(),
        get_health_status=lambda: {"status": "healthy"},
    )
    monitor = HealthMonitor()
    monitor.started_monotonic = time.monotonic()
    monitor.set_components(
        database_writer=writer,
        recovery_status=lambda: radar_service.recovery_status,
    )
    radar_service.health_monitor = monitor
    radar_service.recovery_status = {"storage": "database", "restored": True}

    await radar_service._fail_execution(FatalExecutionError("model mutated"))
    await monitor._perform_health_check()

    assert radar_service.shutdown_event.is_set()
    writer.write_heartbeat.assert_not_awaited()
    assert "radar.health_check_failed" not in caplog.text
    monitor.get_health_status()


@pytest.mark.asyncio
async def test_readings_after_a_fatal_error_are_dropped_unprocessed(monkeypatch):
    radar_service = _radar_service(monkeypatch)
    process = AsyncMock()
    monkeypatch.setattr(radar_service, "_process_locked_reading", process)

    await radar_service._handle_reading(SimpleNamespace(reading_id="r"))
    radar_service._fatal_error = FatalExecutionError("fenced")
    await radar_service._handle_reading(SimpleNamespace(reading_id="r"))

    process.assert_awaited_once()


@pytest.mark.asyncio
async def test_checkpoint_if_due_skips_export_and_dispatch_when_not_due(monkeypatch):
    """Readings that do not trigger a checkpoint must neither dispatch nor export."""
    from off_key_mqtt_radar.coverage import CoverageTracker
    from off_key_mqtt_radar.runtime_checkpoint import ProcessorCheckpoint

    radar_service = _radar_service(monkeypatch)
    radar_service.config.checkpoint_interval = 10

    export_calls = 0
    snapshot_calls = 0
    runtime_calls = 0
    refresh_calls = 0

    class _Primary:
        processed_count = 1
        last_checkpoint = 0
        state = SimpleNamespace(value="warming_up")

        def checkpoint_phase(self):
            return self.state.value

        def refresh_background_state(self):
            nonlocal refresh_calls
            refresh_calls += 1

        def export_checkpoint(self):
            nonlocal export_calls
            export_calls += 1
            return {"adaptive_state": self.state.value}

    primary = _Primary()
    coverage = CoverageTracker()
    orig_snapshot_json = coverage.snapshot_json

    def counted_snapshot_json():
        nonlocal snapshot_calls
        snapshot_calls += 1
        return orig_snapshot_json()

    monkeypatch.setattr(coverage, "snapshot_json", counted_snapshot_json)

    class _Runtime:
        async def call(self, operation, *args):
            nonlocal runtime_calls
            runtime_calls += 1
            return operation(*args)

    radar_service.detector = SimpleNamespace(primary_service=primary)
    radar_service._detector_runtime = _Runtime()
    radar_service.coverage = coverage
    radar_service.message_processor = SimpleNamespace(
        received_message_count=1,
        export_counters=lambda: ProcessorCheckpoint(received_message_count=1),
        export_observation_watermarks=dict,
    )
    radar_service.telemetry_log = SimpleNamespace(
        processed_position=lambda: 1,
        processed_watermark=lambda: None,
        position=1,
    )
    radar_service.database_writer = SimpleNamespace(
        raise_if_fenced=lambda: None,
        commit_checkpoint=AsyncMock(),
    )
    radar_service._checkpoint_codec = SimpleNamespace(
        encode=lambda _cp: {
            "processed_count": primary.processed_count,
            "saved_at": SimpleNamespace(isoformat=lambda: "2026-01-01T00:00:00+00:00"),
        }
    )
    radar_service._checkpoint_ready = True
    radar_service._checkpoint_phase = "warming_up"
    radar_service._checkpoint_saved_monotonic = time.monotonic()
    radar_service._checkpoint_received_count = 1
    radar_service._checkpoint_gap = (0, 0, None)

    # Not due: neither _checkpoint_if_due nor direct _freeze_checkpoint may export.
    await radar_service._checkpoint_if_due()
    assert runtime_calls == 0
    assert export_calls == 0
    assert snapshot_calls == 0

    assert radar_service._freeze_checkpoint(force=False) is None
    assert export_calls == 0
    assert snapshot_calls == 0
    assert refresh_calls == 1

    # Due by interval: dispatches once, exports once, commits once.
    primary.processed_count = 10
    await radar_service._checkpoint_if_due()
    assert runtime_calls == 1
    assert export_calls == 1
    assert snapshot_calls == 1
    assert radar_service.database_writer.commit_checkpoint.await_count == 1

    # Due by phase transition: dispatches and exports immediately.
    primary.state = SimpleNamespace(value="operational")
    await radar_service._checkpoint_if_due()
    assert runtime_calls == 2
    assert export_calls == 2
    assert radar_service.database_writer.commit_checkpoint.await_count == 2

    # Due by coverage gap: dispatches and exports immediately.
    coverage.record_drop("stale_reading")
    await radar_service._checkpoint_if_due()
    assert runtime_calls == 3
    assert export_calls == 3
    assert radar_service.database_writer.commit_checkpoint.await_count == 3


def test_process_rss_mb_caches_within_ttl_and_fresh_bypasses(monkeypatch):
    from off_key_mqtt_radar import memory as memory_module

    reads = 0
    now = [100.0]

    class _FakeProc:
        def memory_info(self):
            nonlocal reads
            reads += 1
            return SimpleNamespace(rss=(10 + reads) * 1024 * 1024)

    monkeypatch.setattr(memory_module, "_current_process", lambda: _FakeProc())
    monkeypatch.setattr(memory_module.time, "monotonic", lambda: now[0])
    memory_module.clear_rss_cache()

    first = memory_module.process_rss_mb()
    second = memory_module.process_rss_mb()
    assert first == second == 11.0
    assert reads == 1

    # Bypassing the cache forces an immediate OS read.
    fresh = memory_module.process_rss_mb(fresh=True)
    assert fresh == 12.0
    assert reads == 2

    # Advancing past the TTL refreshes automatically.
    now[0] += memory_module.RSS_CACHE_SECONDS + 0.1
    expired = memory_module.process_rss_mb()
    assert expired == 13.0
    assert reads == 3


@pytest.mark.parametrize("strategy", ["adaptive_stream", "static_baseline"])
def test_process_data_point_uses_lightweight_model_info(strategy, monkeypatch):
    from off_key_core.schemas.radar import AdaptiveStreamConfig, StaticBaselineConfig
    from off_key_mqtt_radar.adaptive_detector import AdaptiveStreamDetectionService
    from off_key_mqtt_radar.config.config import RadarConfig
    from off_key_mqtt_radar.detector import StaticConformalDetectionService

    from tests.support.form_pipeline import form_radar_config

    monitoring = (
        AdaptiveStreamConfig(
            model_type="aberrant_knn",
            model_params={"k": 1, "window_size": 8},
            training_window_size=2,
            calibration_window_size=2,
        )
        if strategy == "adaptive_stream"
        else StaticBaselineConfig(
            model_params={"n_estimators": 8},
            training_window_size=20,
            calibration_window_size=8,
        )
    )
    config = form_radar_config(monitoring, ["telemetry/entity/x"], RadarConfig)
    service = (
        AdaptiveStreamDetectionService(config)
        if strategy == "adaptive_stream"
        else StaticConformalDetectionService(config)
    )
    try:
        monkeypatch.setattr(
            service,
            "get_model_info",
            lambda: pytest.fail("get_model_info must not run per observation"),
        )
        result = service.process_data_point(
            {"x": 1.0}, topic="telemetry/entity/x", charger_id="entity"
        )
        assert result.model_info["strategy"] == strategy
        assert result.model_info["model_type"] == config.monitoring.model_type
    finally:
        service.shutdown()
