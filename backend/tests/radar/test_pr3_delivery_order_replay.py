"""Unit tests for PR 3 Dojo delivery-order replay vs event-time replay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from off_key_core.models.dojo_runs import BoundSeries, bind_dataset
from off_key_core.models.pipelines import compile_pipeline
from off_key_core.schemas.dojo import RunAlignment
from off_key_mqtt_radar.dojo.replay import Replay, detection_config
from tests.support.pipelines import chained

MEMORY_LIMIT_MB = 16384


def _single_input_execution():
    definition = compile_pipeline(chained("adaptive_stream", slots=("a",))).definition
    slot = definition.input_slots[0]
    return bind_dataset(
        definition,
        {
            slot.id: BoundSeries(
                id="series-1", position=0, name=slot.id, unit=None
            )
        },
        run_id="run-1",
    )


def test_delivery_replay_preserves_event_time_and_accepts_skewed_live_clock():
    """Delivery-order replay uses received_at as receipt clock and tolerates live skew."""
    alignment = RunAlignment(replay_order="delivery")
    config = detection_config(_single_input_execution(), alignment, MEMORY_LIMIT_MB)
    assert config.future_tolerance_seconds > 0.0

    event_config = detection_config(
        _single_input_execution(), RunAlignment(replay_order="event_time"), MEMORY_LIMIT_MB
    )
    assert event_config.future_tolerance_seconds == 0.0

    replay = Replay(config)
    try:
        base = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
        # First observation arrives with +2s positive client clock skew (valid live!).
        r1 = replay.step(
            "series-1",
            (base + timedelta(seconds=2)).timestamp(),
            20.0,
            received_at=base.timestamp(),
            log_seq=101,
        )
        # Second observation arrives 5s later with an earlier event_time (-1s late!).
        # Live RADAR rejects out-of-order timestamps on the same reading and records
        # a coverage drop; delivery replay reproduces that exact live drop instead
        # of silently reordering it before r1.
        r2 = replay.step(
            "series-1",
            (base + timedelta(seconds=1)).timestamp(),
            20.5,
            received_at=(base + timedelta(seconds=5)).timestamp(),
            log_seq=102,
        )
        # Third observation arrives in order and is scored normally.
        r3 = replay.step(
            "series-1",
            (base + timedelta(seconds=6)).timestamp(),
            21.0,
            received_at=(base + timedelta(seconds=6)).timestamp(),
            log_seq=103,
        )
        assert r1 is not None
        assert r1.timestamp == base + timedelta(seconds=2)
        assert r2 is None
        assert replay.coverage.snapshot().dropped_message_count == 1
        assert r3 is not None
        assert r3.timestamp == base + timedelta(seconds=6)
    finally:
        replay.close()
