import pytest
from off_key_core.schemas.radar_launch import MonitorLaunch
from off_key_radar.config.config import RadarConfig, radar_config
from pydantic import ValidationError

from tests.support.form_pipeline import form_monitor_launch, form_radar_config

TOPIC = "telemetry/charger-sim-1/sine"


def _run(monitoring=None, **fields) -> RadarConfig:
    """What a monitor runs from the launch of this component graph."""
    launch = form_monitor_launch(monitoring, [TOPIC], **fields)
    return radar_config(MonitorLaunch.model_validate_json(launch.model_dump_json()))


@pytest.fixture(autouse=True)
def _isolated_topic_environment(monkeypatch):
    monkeypatch.delenv("MQTT_SOURCE_TOPICS", raising=False)


def test_mqtt_radar_config_mutable_defaults_are_isolated():
    cfg_one = form_radar_config(None, [TOPIC], RadarConfig)
    cfg_two = form_radar_config(None, [TOPIC], RadarConfig)

    cfg_one.subscription_topics.append("telemetry/charger-sim-1/cosine")
    cfg_one.silence_after_seconds["sine"] = 60.0

    assert cfg_two.subscription_topics == [TOPIC]
    assert cfg_two.silence_after_seconds == {}


@pytest.mark.parametrize(
    "topics, message",
    [
        (["telemetry/+/sine"], "concrete MQTT topics"),
        (
            [
                "telemetry/charger-a/sine",
                "telemetry/charger-b/cosine",
            ],
            "exactly one entity",
        ),
    ],
)
def test_mqtt_radar_config_rejects_ambiguous_static_sensor_assignments(topics, message):
    with pytest.raises((ValidationError, ValueError), match=message):
        form_radar_config(None, topics, RadarConfig)


def test_a_launch_requires_a_component_graph():
    launch = form_monitor_launch().model_dump(mode="json")
    del launch["component_graph"]

    with pytest.raises(ValidationError, match=r"component_graph"):
        MonitorLaunch.model_validate(launch)


def test_radar_settings_parse_the_hold_timing():
    config = _run(performance={"hold_intervals": 4.5, "minimum_hold_seconds": 12.5})
    assert (config.hold_intervals, config.minimum_hold_seconds) == (4.5, 12.5)
