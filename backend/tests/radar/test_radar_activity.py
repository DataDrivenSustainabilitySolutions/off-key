"""Health describes current useful activity, independently of cumulative counts."""

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from off_key_radar.activity import ActivityTracker, evaluate_activity
from off_key_radar.health_monitor import HealthMonitor
from off_key_radar.models import AnomalyResult, Reading


def _result(phase="ready", **context):
    return AnomalyResult(
        anomaly_score=0.5,
        is_anomaly=False,
        severity="low",
        timestamp=datetime.now(UTC),
        model_info={},
        raw_data={"a": 1.0},
        context={"static_conformal": {"phase": phase}, **context},
    )


def _input(tracker, sensor, clock):
    tracker.record_input(
        sensor,
        Reading(
            reading_id=sensor,
            value=1.0,
            received_at=datetime.now(UTC),
            received_monotonic=clock,
        ),
    )


def _health(tracker, *, state="ready", processed_count=10, database_health=None):
    monitor = HealthMonitor()
    monitor.started_monotonic = time.monotonic()
    monitor.set_components(
        detector=SimpleNamespace(
            get_health_info=lambda: {
                "state": "healthy",
                "primary_service_stats": {
                    "strategy": "static_baseline",
                    "state": state,
                    "training_collected_samples": 3,
                    "training_window_size": 10,
                },
            }
        ),
        message_processor=SimpleNamespace(
            get_metrics=lambda: {
                "message_count": processed_count,
                "processed_message_count": processed_count,
                "activity": tracker.snapshot(),
            },
            # Each reading's value counts for five seconds.
            stale_after_seconds=lambda: dict.fromkeys(
                tracker.snapshot()["required_sensors"], 5.0
            ),
        ),
        database_writer=SimpleNamespace(get_health_status=lambda: database_health)
        if database_health
        else None,
    )
    return monitor.get_health_status()


def test_each_reading_is_judged_against_its_own_limit():
    tracker = ActivityTracker({"fast", "slow"}, clock=lambda: 200.0)
    _input(tracker, "fast", 160.0)
    _input(tracker, "slow", 40.0)
    activity = evaluate_activity(
        tracker.snapshot(),
        stale_after_seconds={"fast": 30.0, "slow": 180.0},
        inference_expected=False,
        database_health={},
    )
    # 40 s is too old for a reading every 10 s; 160 s is fine for one a minute.
    assert activity.stale_sensors == ["fast"]
    assert activity.stale_after_seconds == {"fast": 30.0, "slow": 180.0}


def test_receipt_clocks_include_time_spent_waiting_in_queue():
    tracker = ActivityTracker({"a"}, clock=lambda: 100.0)
    _input(tracker, "a", 90.0)
    activity = evaluate_activity(
        tracker.snapshot(),
        stale_after_seconds={"a": 5.0},
        inference_expected=False,
        database_health={},
    )
    assert activity.stale_sensors == ["a"]
    assert activity.inputs_stalled


def test_missing_or_silent_inputs_degrade_health_without_a_new_callback():
    clock = [100.0]
    tracker = ActivityTracker({"a", "b"}, clock=lambda: clock[0])
    for sensor in ("a", "b"):
        _input(tracker, sensor, clock[0])
    tracker.record_result(_result())
    assert _health(tracker).status == "healthy"
    clock[0] = 106.0
    status = _health(tracker)
    assert status.status == "degraded"
    operational = status.metrics["operational_status"]
    assert operational["stage"] == "degraded"
    assert operational["activity"]["stale_sensors"] == ["a", "b"]
    assert operational["activity"]["inference_stalled"]
    assert not operational["is_stale"]
    # A still-publishing sensor cannot hide its stale peer.
    _input(tracker, "a", clock[0])
    assert _health(tracker).metrics["activity"]["stale_sensors"] == ["b"]
    _input(tracker, "b", clock[0])
    tracker.record_result(_result())
    assert _health(tracker).metrics["operational_status"]["stage"] == "operational"


def test_restored_counts_wait_for_real_runtime_inference():
    clock = [100.0]
    tracker = ActivityTracker({"a", "b"}, clock=lambda: clock[0])
    status = _health(tracker, processed_count=1200)
    assert status.metrics["operational_status"]["stage"] == "waiting_for_data"
    assert status.metrics["activity"]["missing_sensors"] == ["a", "b"]
    clock[0] = 106.0
    assert _health(tracker, processed_count=1200).status == "degraded"


def test_stale_input_overlay_preserves_training_progress():
    clock = [100.0]
    tracker = ActivityTracker({"a"}, clock=lambda: clock[0])
    _input(tracker, "a", clock[0])
    tracker.record_result(_result("collecting"))
    clock[0] = 106.0
    status = _health(tracker, state="collecting")
    operational = status.metrics["operational_status"]
    assert operational["stage"] == "degraded"
    assert operational["progress"] == {"current": 3, "target": 10}
    assert not operational["activity"]["inference_stalled"]


def test_old_successful_write_is_only_a_problem_when_evidence_is_pending():
    tracker = ActivityTracker({"a"}, clock=lambda: 100.0)
    _input(tracker, "a", 100.0)
    tracker.record_result(_result())
    database_health = {
        "status": "healthy",
        "last_persisted_at": "2026-01-01T00:00:00Z",
        "persistence_timeout_seconds": 10.0,
        "oldest_pending_age_seconds": None,
    }
    assert _health(tracker, database_health=database_health).status == "healthy"
    database_health["oldest_pending_age_seconds"] = 11.0
    status = _health(tracker, database_health=database_health)
    assert status.status == "degraded"
    assert status.metrics["activity"]["persistence_stalled"]
    assert "persisted" in status.metrics["operational_status"]["detail"]


def test_observations_a_gate_holds_back_are_progress_not_a_stall():
    clock = [100.0]
    tracker = ActivityTracker(set(), clock=lambda: clock[0])
    tracker.record_result(_result())
    clock[0] = 130.0
    # A Gate held these back: processed as designed, never scored.
    tracker.record_result(_result("held_back"))

    def activity():
        return evaluate_activity(
            tracker.snapshot(),
            stale_after_seconds={},
            inference_expected=True,
            database_health={},
        )

    assert not activity().inference_stalled
    assert tracker.snapshot()["last_inference_age_seconds"] == 30.0
    # Without any reading's limit the monitor gets the 30 s minimum hold.
    clock[0] = 161.0
    assert activity().inference_stalled


def test_uptime_follows_the_monotonic_clock_and_reports_utc(monkeypatch):
    from off_key_radar import health_monitor

    clock = SimpleNamespace(
        monotonic=lambda: 50.0,
        time=time.time,
    )
    monkeypatch.setattr(health_monitor, "time", clock)
    monitor = HealthMonitor()
    assert monitor.get_health_status().status == "failed"

    monitor.started_monotonic = 20.0
    status = monitor.get_health_status()

    # A wall clock set back by an hour would have reported a negative uptime.
    assert status.uptime_seconds == 30.0
    assert status.metrics["uptime_seconds"] == 30.0
    assert status.timestamp.utcoffset() == timedelta(0)


def test_component_graph_monitor_reports_inference_stalled_when_silent():
    clock = [100.0]
    tracker = ActivityTracker({"a"}, clock=lambda: clock[0])
    _input(tracker, "a", clock[0])
    tracker.record_result(
        AnomalyResult(
            anomaly_score=0.1,
            is_anomaly=False,
            severity="normal",
            timestamp=datetime.now(UTC),
            model_info={"strategy": "component_graph", "model_type": "component_graph"},
            raw_data={"a": 1.0},
            context={"component_graph": {"phase": "operational"}},
        )
    )
    monitor = HealthMonitor()
    monitor.started_monotonic = time.monotonic()
    monitor.set_components(
        detector=SimpleNamespace(
            get_health_info=lambda: {
                "state": "healthy",
                "primary_service_stats": {
                    "strategy": "component_graph",
                    "state": "operational",
                    "phase": "operational",
                },
            }
        ),
        message_processor=SimpleNamespace(
            get_metrics=lambda: {
                "message_count": 1,
                "processed_message_count": 1,
                "activity": tracker.snapshot(),
            },
            stale_after_seconds=lambda: {"a": 5.0},
        ),
    )
    assert monitor.get_health_status().status == "healthy"
    clock[0] = 106.0
    status = monitor.get_health_status()
    assert status.status == "degraded"
    assert status.metrics["operational_status"]["activity"]["inference_stalled"]


def test_component_graph_monitor_waits_for_first_reading_without_degrading():
    clock = [100.0]
    tracker = ActivityTracker({"a"}, clock=lambda: clock[0])
    monitor = HealthMonitor()
    monitor.started_monotonic = time.monotonic()
    monitor.set_components(
        detector=SimpleNamespace(
            get_health_info=lambda: {
                "state": "healthy",
                "primary_service_stats": {
                    "strategy": "component_graph",
                    "state": "operational",
                    "phase": "operational",
                },
            }
        ),
        message_processor=SimpleNamespace(
            get_metrics=lambda: {
                "message_count": 0,
                "processed_message_count": 0,
                "activity": tracker.snapshot(),
            },
            stale_after_seconds=lambda: {"a": 5.0},
        ),
    )
    clock[0] = 200.0
    status = monitor.get_health_status()
    assert status.status == "healthy"
    assert status.metrics["operational_status"]["stage"] == "waiting_for_data"
    assert not status.metrics["operational_status"]["activity"]["inference_stalled"]
    assert not status.metrics["operational_status"]["activity"]["inputs_stalled"]


def test_runtime_and_persistence_degradation_override_stale_input_detail():
    clock = [100.0]
    tracker = ActivityTracker({"a"}, clock=lambda: clock[0])
    _input(tracker, "a", clock[0])
    tracker.record_result(_result())
    clock[0] = 106.0

    # Stale inputs + stalled persistence must report the persistence failure.
    status = _health(
        tracker,
        database_health={
            "status": "healthy",
            "persistence_timeout_seconds": 5.0,
            "oldest_pending_age_seconds": 10.0,
        },
    )
    assert status.metrics["operational_status"]["stage"] == "degraded"
    assert "persisted" in status.metrics["operational_status"]["detail"]

    # Stale inputs + unhealthy database must report runtime degradation, not quiet
    # inputs.
    status = _health(
        tracker,
        database_health={"status": "unhealthy", "reason": "connection_lost"},
    )
    assert status.metrics["operational_status"]["stage"] == "degraded"
    assert status.metrics["operational_status"]["detail"] == "RADAR runtime is degraded"
