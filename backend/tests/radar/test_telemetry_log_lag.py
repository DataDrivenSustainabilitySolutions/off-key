"""How far a monitor's reading of the telemetry log trails its newest row."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from off_key_mqtt_radar.health_monitor import HealthMonitor
from off_key_mqtt_radar.telemetry_log import LogClock, TelemetryLogReader

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def row(log_seq: int, received_at: datetime):
    return SimpleNamespace(
        log_seq=log_seq,
        reading_id="r",
        timestamp=received_at,
        received_at=received_at,
        value=1.0,
        value_bool=None,
        value_text=None,
    )


@pytest.mark.asyncio
async def test_lag_is_the_age_of_the_newest_row_read_until_caught_up():
    reader = TelemetryLogReader(lambda: None, ["r"], clock=LogClock())

    async def handle(reading):
        return None

    reader.set_handler(handle)
    reader.cursor = reader.position = 0
    assert reader.lag_seconds(NOW) is None

    # A full batch of old rows: the reader is ten minutes behind.
    await reader._hand_over(row(1, NOW - timedelta(minutes=10)))
    assert reader.lag_seconds(NOW) == 600.0
    assert reader.get_health_status()["lag_seconds"] > 0

    reader.caught_up = True
    assert reader.lag_seconds(NOW) == 0.0


def test_the_heartbeat_carries_the_log_lag():
    status = HealthMonitor()._build_operational_status(
        service_status="healthy",
        components={"telemetry_log": {"lag_seconds": 42.0, "coverage": {}}},
        processor_metrics={},
    )
    assert status["log_lag_seconds"] == 42.0
