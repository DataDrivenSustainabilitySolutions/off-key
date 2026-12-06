"""The processor turns a monitor's bound readings into observations."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from off_key_core.schemas.pipelines import BoundInput
from off_key_core.schemas.radar import MonitorTiming
from off_key_mqtt_radar.feature_validation import TelemetryFeatureValidator
from off_key_mqtt_radar.message_processor import MessageProcessor
from off_key_mqtt_radar.models import AnomalyResult, Reading


def bound(*keys: str) -> list[BoundInput]:
    return [
        BoundInput(
            slot_id=f"slot-{key}",
            reading_id=f"reading-{key}",
            entity_id="charger-1",
            accepted_topic=f"telemetry/charger-1/{key}",
            input_key=key,
        )
        for key in keys
    ]


def _build_processor(keys=(), **alignment) -> MessageProcessor:
    return MessageProcessor(
        detector=MagicMock(),
        feature_validator=TelemetryFeatureValidator(),
        memory_manager=MagicMock(),
        inputs=bound(*keys),
        **alignment,
    )


def reading(key: str, value, at: datetime | None = None, **fields) -> Reading:
    at = at or datetime.now(UTC)
    return Reading(
        reading_id=f"reading-{key}",
        value=value,
        received_at=at,
        received_monotonic=at.timestamp(),
        **fields,
    )


def test_the_required_readings_are_the_bound_input_keys():
    assert _build_processor(("voltage", "current")).required_sensors == {
        "voltage",
        "current",
    }


def test_align_features_passes_a_single_value_through_without_required_readings():
    processor = _build_processor()
    timestamp = datetime.now(UTC).timestamp()

    features, alignment = processor._align_features(
        charger_id="charger-1",
        sensor_type="voltage",
        data={"voltage": 230.5},
        sample_timestamp=timestamp,
    )

    assert features == {"voltage": 230.5}
    assert alignment["alignment_status"] == "aligned"
    assert alignment["aligned_vector"] is False
    assert alignment["input_timestamps"] == {"voltage": timestamp}


class Clock:
    def __init__(self, now: float = 100.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def _aligning(sensors, clock, **timing):
    return _build_processor(
        tuple(sorted(sensors)),
        timing=MonitorTiming(**timing),
        clock=clock,
        monotonic=clock,
    )


def test_align_features_forms_an_observation_from_every_reading():
    clock = Clock()
    processor = _aligning({"voltage", "current"}, clock)

    features, alignment = processor._align_features(
        "charger-1", "voltage", {"voltage": 230.5}, sample_timestamp=100.0
    )
    assert features is None
    assert alignment["alignment_status"] == "missing_reading"
    assert alignment["missing_sensors"] == ["current"]

    clock.now = 101.0
    features, alignment = processor._align_features(
        "charger-1", "current", {"current": 18.2}, sample_timestamp=101.0
    )
    assert features == {"voltage": 230.5, "current": 18.2}
    assert alignment["alignment_status"] == "aligned"
    assert alignment["aligned_vector"] is True
    assert alignment["input_timestamps"] == {"voltage": 100.0, "current": 101.0}
    assert alignment["sample_timestamp"] == 101.0
    assert "held_sensors" not in alignment


def test_a_slow_reading_is_held_and_named_in_the_context():
    clock = Clock()
    processor = _aligning({"fast", "slow"}, clock)
    for at in range(100, 230, 10):
        clock.now = at
        processor._align_features("c", "fast", {"fast": at}, sample_timestamp=at)
        if at % 60 == 40:
            clock.now = at + 1
            processor._align_features(
                "c", "slow", {"slow": at + 1}, sample_timestamp=at + 1
            )
    clock.now = 230
    features, alignment = processor._align_features(
        "c", "fast", {"fast": 230}, sample_timestamp=230
    )
    assert features == {"fast": 230, "slow": 221}
    assert alignment["held_sensors"] == ["slow"]


def test_a_reading_that_stops_drops_observations_and_counts_them():
    clock = Clock()
    processor = _aligning(
        {"fast", "slow"}, clock, hold_intervals=3, minimum_hold_seconds=1
    )
    processor.coverage = MagicMock()
    for at in range(100, 190, 10):
        clock.now = at
        processor._align_features("c", "fast", {"fast": at}, sample_timestamp=at)
        if at in (100, 120):
            processor._align_features(
                "c", "slow", {"slow": at + 1}, sample_timestamp=at + 1
            )
    clock.now = 190
    features, alignment = processor._align_features(
        "c", "fast", {"fast": 190}, sample_timestamp=190
    )
    assert features is None
    assert alignment["alignment_status"] == "stale_reading"
    assert alignment["stale_sensors"] == ["slow"]
    processor.coverage.record_drop.assert_called_with("stale_reading")
    assert processor.stale_after_seconds() == {"fast": 30.0, "slow": 60.0}


@pytest.mark.parametrize("value", [None, float("nan"), float("inf")])
def test_a_reading_without_a_finite_value_is_counted_and_dropped(value):
    processor = _build_processor(("voltage",))
    processor.coverage = MagicMock()

    assert processor.process(reading("voltage", value)) is None

    processor.coverage.record_drop.assert_called_once_with("invalid_features")
    processor.detector.process.assert_not_called()


def test_a_reading_the_monitor_does_not_bind_is_dropped():
    processor = _build_processor(("voltage",))
    processor.coverage = MagicMock()

    assert processor.process(reading("current", 1.0)) is None

    processor.coverage.record_drop.assert_called_once_with("invalid_features")


def _scoring(raw_data):
    detector = MagicMock()
    detector.process.return_value = AnomalyResult(
        anomaly_score=0.1,
        is_anomaly=False,
        severity="low",
        timestamp=datetime.now(UTC),
        model_info={},
        raw_data=raw_data,
        topic="telemetry/charger-1/voltage",
        charger_id="charger-1",
        context={},
    )
    memory_manager = MagicMock()
    memory_manager.should_cleanup.return_value = False
    return MessageProcessor(
        detector=detector,
        feature_validator=TelemetryFeatureValidator(),
        memory_manager=memory_manager,
        inputs=bound("voltage"),
    )


def test_a_reading_is_scored_at_the_time_it_was_received():
    processor = _scoring({"voltage": 230.0})
    received = datetime.now(UTC) - timedelta(seconds=5)

    result = processor.process(reading("voltage", 230.0, received))

    assert result is not None
    assert result.timestamp == received
    assert result.context["canonical_sample_timestamp"] == received.isoformat()
    assert result.context["alignment"]["input_timestamps"] == {
        "voltage": received.timestamp()
    }
    processor.detector.process.assert_called_once_with(
        {"voltage": 230.0},
        topic="telemetry/charger-1/voltage",
        charger_id="charger-1",
        timestamp=received.timestamp(),
    )


def test_the_last_reading_of_a_log_read_requests_a_diagnostic_sample():
    processor = _scoring({"voltage": 1.0})
    diagnostics = processor.detector.primary_service.diagnostics

    processor.process(reading("voltage", 1.0))
    diagnostics.sample_next.assert_not_called()
    processor.process(reading("voltage", 2.0, sample=True))
    diagnostics.sample_next.assert_called_once_with()
