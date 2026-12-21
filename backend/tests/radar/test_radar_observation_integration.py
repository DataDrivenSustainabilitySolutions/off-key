"""Logged readings cannot rewind a monitor."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from off_key_radar import service as service_module
from off_key_radar.config.config import RadarConfig
from off_key_radar.config.runtime import clear_radar_runtime_settings_cache
from off_key_radar.models import AnomalyResult
from off_key_radar.service import RadarService, RestoredRuntime

from tests.support.form_pipeline import form_radar_config
from tests.support.mqtt import wait_until
from tests.support.telemetry_log import log_reading, log_readings

pytestmark = pytest.mark.radar_integration

TOPIC = "telemetry/observation/x"


class _StubDetector:
    def __init__(self) -> None:
        self.processed_count = 0

    def process_data_point(
        self,
        features,
        timestamp=None,
        topic=None,
        charger_id=None,
        context=None,
        readings=None,
        **_kwargs,
    ):
        self.processed_count += 1
        return AnomalyResult(
            anomaly_score=0.1,
            is_anomaly=False,
            severity="normal",
            timestamp=timestamp or datetime.now(UTC),
            model_info={"strategy": "component_graph", "model_type": "component_graph"},
            raw_data=dict(features),
            processed_features=dict(features),
            topic=topic,
            charger_id=charger_id,
            context={
                "component_graph": {
                    "phase": "operational",
                    "sequence_number": self.processed_count,
                }
            },
            readings=readings or {},
        )

    def refresh_background_state(self) -> None:
        pass

    def get_pipeline_state(self) -> dict:
        return {}

    def get_health_info(self) -> dict:
        return {
            "state": "operational",
            "primary_service_stats": {
                "phase": "operational",
                "processed_count": self.processed_count,
            },
        }

    def shutdown(self) -> None:
        pass


@pytest.mark.asyncio
async def test_real_single_sensor_monitor_rejects_a_logged_regression(
    telemetry_log, monkeypatch
):
    config = form_radar_config(
        None,
        [TOPIC],
        RadarConfig,
        service_id="observation-monitor",
        db_write_enabled=False,
        minimum_hold_seconds=2,
        future_tolerance_seconds=1,
        health_check_interval=0.05,
        log_poll_seconds=0.01,
    )
    monkeypatch.setattr(service_module, "get_radar_config", lambda: config)
    clear_radar_runtime_settings_cache()
    monitor = RadarService()
    monkeypatch.setattr(
        monitor,
        "_setup_anomaly_detection",
        AsyncMock(return_value=RestoredRuntime(service=_StubDetector())),
    )
    start = datetime.now(UTC)
    try:
        await monitor.start()
        # Logged in this order: the third was received before the second.
        await log_readings(
            telemetry_log,
            [
                (TOPIC, 1.0, start),
                (TOPIC, 1.0, start + timedelta(seconds=1)),
                (TOPIC, 1.0, start + timedelta(milliseconds=500)),
            ],
        )
        await wait_until(lambda: monitor.message_processor.received_message_count == 3)
        assert monitor.detector.primary_service.processed_count == 2
        assert monitor.coverage.snapshot().dropped_by_reason == {
            "observation_regression": 1,
        }
        previous_input = monitor.message_processor.activity.snapshot()["last_input_at"]
        assert previous_input is not None
        await log_reading(telemetry_log, TOPIC, 2.0, start + timedelta(seconds=2))
        await wait_until(lambda: monitor.detector.primary_service.processed_count == 3)
        assert (
            monitor.message_processor.activity.snapshot()["last_input_at"]
            >= previous_input
        )
    finally:
        await monitor.stop()
        clear_radar_runtime_settings_cache()
