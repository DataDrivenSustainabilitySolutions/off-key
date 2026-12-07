"""Regressions for the serial model owner."""

import asyncio
import threading
from types import SimpleNamespace

import pytest
from off_key_core.schemas.radar import StaticBaselineConfig
from off_key_mqtt_radar.config.config import RadarConfig
from off_key_mqtt_radar.detector import StaticConformalDetectionService
from off_key_mqtt_radar.detector_handle import DetectorHandle
from off_key_mqtt_radar.detector_runtime import DetectorRuntime

from tests.support.form_pipeline import form_radar_config

pytestmark = pytest.mark.radar_integration


async def test_model_owner_serializes_real_detector_work_and_keeps_loop_responsive():
    detector = StaticConformalDetectionService(
        form_radar_config(
            StaticBaselineConfig(
                model_params={"n_estimators": 8},
                training_window_size=20,
                calibration_window_size=8,
            ),
            ["telemetry/charger-sim-1/x"],
            RadarConfig,
        ),
    )
    wrapped = DetectorHandle(detector)
    runtime = DetectorRuntime(wrapped)
    threads = set()
    ticks = 0
    done = asyncio.Event()

    async def heartbeat():
        nonlocal ticks
        while not done.is_set():
            ticks += 1
            await asyncio.sleep(0.001)

    def process(index):
        threads.add(threading.get_ident())
        return wrapped.process({"x": float(index % 7)})

    ticker = asyncio.create_task(heartbeat())
    try:
        await asyncio.gather(*(runtime.call(process, index) for index in range(40)))
        assert detector.processed_count == 40
        assert len(threads) == 1
        assert threading.get_ident() not in threads
        assert ticks > 1
        assert (
            runtime.get_health_info()["primary_service_stats"]["processed_count"] == 40
        )
    finally:
        done.set()
        await ticker
        await runtime.stop()
        detector.shutdown()


async def test_cancelled_call_finishes_the_model_operation_before_reraising():
    """A thread cannot be interrupted, so cancellation waits for the mutation."""
    runtime = DetectorRuntime(
        SimpleNamespace(
            get_health_info=lambda: {"state": "healthy"},
            primary_service=SimpleNamespace(
                refresh_background_state=lambda: None,
                get_pipeline_state=lambda: None,
            ),
        )
    )
    started, release = threading.Event(), threading.Event()
    finished = []

    def mutate():
        started.set()
        release.wait(timeout=10)
        finished.append(True)

    call = asyncio.create_task(runtime.call(mutate))
    try:
        await asyncio.to_thread(started.wait, 10)
        call.cancel()
        await asyncio.sleep(0)
        assert not call.done()
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await call
        assert finished == [True]
    finally:
        release.set()
        await runtime.stop()


@pytest.mark.parametrize("failure_boundary", ["health", "copy"])
async def test_diagnostic_failure_preserves_inference_and_original_exception(
    monkeypatch, failure_boundary
):
    detector = StaticConformalDetectionService(
        form_radar_config(None, ["telemetry/charger-sim-1/x"], RadarConfig)
    )
    wrapped = DetectorHandle(detector)
    runtime = DetectorRuntime(wrapped)
    try:
        await runtime.refresh()
        original_health = wrapped.get_health_info

        class UncopyableDiagnostic:
            def __deepcopy__(self, _memo):
                raise RuntimeError("diagnostic refresh failed")

        def broken_health():
            if failure_boundary == "health":
                raise RuntimeError("diagnostic refresh failed")
            return original_health() | {"uncopyable": UncopyableDiagnostic()}

        monkeypatch.setattr(wrapped, "get_health_info", broken_health)
        result = await runtime.call(wrapped.process, {"x": 1.0})
        assert result.context["static_conformal"]["phase"] == "collecting"
        assert detector.processed_count == 1
        health = runtime.get_health_info()
        assert health["state"] == "degraded"
        assert (
            health["health_snapshot_error"] == "RuntimeError: diagnostic refresh failed"
        )
        assert health["health_snapshot_error_count"] == 1
        assert health["primary_service_stats"]["processed_count"] == 0

        original_error = ValueError("original operation failed")

        def failed_operation():
            raise original_error

        with pytest.raises(ValueError) as captured:
            await runtime.call(failed_operation)
        assert captured.value is original_error
        assert runtime.get_health_info()["health_snapshot_error_count"] == 2

        monkeypatch.setattr(wrapped, "get_health_info", original_health)
        await runtime.refresh()
        health = runtime.get_health_info()
        assert health["state"] == "healthy"
        assert health["health_snapshot_error"] is None
        assert health["health_snapshot_error_count"] == 2
        assert health["primary_service_stats"]["processed_count"] == 1
    finally:
        await runtime.stop()
        detector.shutdown()


async def test_runtime_throttles_health_snapshots_and_forces_refresh_on_fatal_error(
    monkeypatch,
):
    from off_key_mqtt_radar import detector_runtime as runtime_module
    from off_key_mqtt_radar.execution_errors import FatalExecutionError

    now = [100.0]
    monkeypatch.setattr(runtime_module.time, "monotonic", lambda: now[0])

    health_calls = 0
    refresh_bg_calls = 0
    count = [0]

    def get_health():
        nonlocal health_calls
        health_calls += 1
        return {
            "state": "healthy",
            "primary_service_stats": {"processed_count": count[0]},
        }

    def refresh_bg():
        nonlocal refresh_bg_calls
        refresh_bg_calls += 1

    detector = SimpleNamespace(
        get_health_info=get_health,
        primary_service=SimpleNamespace(
            refresh_background_state=refresh_bg,
            get_pipeline_state=lambda: {"phase": "operational"},
        ),
    )
    runtime = DetectorRuntime(detector, snapshot_interval_seconds=1.0)
    try:
        # First call populates the snapshot.
        await runtime.refresh()
        assert health_calls == 1
        assert refresh_bg_calls == 1

        # Rapid subsequent calls within 1.0s skip health deepcopy, but still refresh bg.
        for _ in range(5):
            now[0] += 0.1
            await runtime.call(lambda: count.__setitem__(0, count[0] + 1))
        assert health_calls == 1
        assert refresh_bg_calls == 6

        # Passing the interval refreshes the snapshot.
        now[0] += 1.0
        await runtime.call(lambda: count.__setitem__(0, count[0] + 1))
        assert health_calls == 2
        assert (
            runtime.get_health_info()["primary_service_stats"]["processed_count"] == 6
        )

        # Explicit refresh() always bypasses the throttle.
        now[0] += 0.05
        await runtime.refresh()
        assert health_calls == 3

        # FatalExecutionError bypasses the throttle so final state stays visible.
        now[0] += 0.05

        def explode():
            count[0] += 1
            raise FatalExecutionError("corrupted state")

        with pytest.raises(FatalExecutionError, match="corrupted state"):
            await runtime.call(explode)
        assert health_calls == 4
        assert (
            runtime.get_health_info()["primary_service_stats"]["processed_count"] == 7
        )
    finally:
        await runtime.stop()
