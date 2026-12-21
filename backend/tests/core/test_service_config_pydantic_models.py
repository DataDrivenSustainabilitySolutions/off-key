import pytest
from off_key_core.schemas.radar import (
    StaticBaselineConfig,
    StaticMartingaleConfig,
)
from off_key_core.schemas.radar_launch import MonitorLaunch
from off_key_radar.config.config import RadarConfig, radar_config
from pydantic import ValidationError

from tests.support.form_pipeline import form_monitor_launch, form_radar_config

TOPIC = "telemetry/charger-sim-1/sine"


def _run(monitoring=None, **fields) -> RadarConfig:
    """What a monitor runs from the launch of this form pipeline."""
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

    with pytest.raises(ValidationError, match=r"component_graph|pipeline"):
        MonitorLaunch.model_validate(launch)


def test_radar_settings_parse_the_hold_timing():
    config = _run(performance={"hold_intervals": 4.5, "minimum_hold_seconds": 12.5})
    assert (config.hold_intervals, config.minimum_hold_seconds) == (4.5, 12.5)


def test_static_baseline_rejects_removed_calibration_fraction():
    with pytest.raises(ValidationError, match="calibration_fraction"):
        StaticBaselineConfig(training_window_size=100, calibration_fraction=0.25)


def test_static_martingale_contract_defaults_and_rejects_legacy_payload():
    config = StaticMartingaleConfig()
    primary = config.trackers[0]
    assert primary.betting_function == "power"
    assert primary.alarm_statistic == "restarted_martingale"
    assert primary.epsilon == 0.5
    assert primary.threshold_config.mode == "manual"
    assert primary.threshold_config.value == 100

    with pytest.raises(ValidationError, match="betting_function"):
        StaticMartingaleConfig(
            betting_function="power",
            alarm_statistic="martingale",
            epsilon=0.75,
            restarted_ville_threshold=50,
        )

    ensemble = StaticMartingaleConfig(
        trackers=[
            {
                "tracker_id": "power",
                "betting_function": "power",
                "alarm_statistic": "restarted_martingale",
                "threshold_config": {"mode": "manual", "value": 100},
                "epsilon": 0.5,
            },
            {
                "tracker_id": "mixture-cusum",
                "betting_function": "simple_mixture",
                "alarm_statistic": "cusum",
                "threshold_config": {"mode": "automatic"},
                "n_grid": 64,
                "min_epsilon": 0.02,
            },
            {
                "tracker_id": "jumper-sr",
                "betting_function": "simple_jumper",
                "alarm_statistic": "shiryaev_roberts",
                "threshold_config": {"mode": "manual", "value": 40},
                "jump": 0.05,
            },
        ]
    )
    assert [tracker.tracker_id for tracker in ensemble.trackers] == [
        "power",
        "mixture-cusum",
        "jumper-sr",
    ]

    with pytest.raises(ValidationError, match="unique"):
        StaticMartingaleConfig(
            trackers=[
                {
                    "tracker_id": "duplicate",
                    "betting_function": "power",
                    "epsilon": 0.5,
                },
                {
                    "tracker_id": "duplicate",
                    "betting_function": "simple_jumper",
                    "jump": 0.01,
                },
            ]
        )
    with pytest.raises(ValidationError, match="Ville thresholds"):
        StaticMartingaleConfig(
            trackers=[
                {
                    "tracker_id": "invalid-threshold",
                    "betting_function": "power",
                    "alarm_statistic": "martingale",
                    "threshold_config": {"mode": "manual", "value": 1},
                    "epsilon": 0.5,
                }
            ]
        )
    with pytest.raises(ValidationError, match="method"):
        StaticMartingaleConfig(method="power")
    with pytest.raises(ValidationError, match="alpha"):
        StaticMartingaleConfig(alpha=0.01)


def test_static_martingale_automatic_threshold_constraints():
    with pytest.raises(ValidationError, match="only available"):
        StaticMartingaleConfig(
            trackers=[
                {
                    "tracker_id": "invalid-auto",
                    "betting_function": "power",
                    "alarm_statistic": "martingale",
                    "threshold_config": {"mode": "automatic"},
                }
            ]
        )

    with pytest.raises(ValidationError, match="use at least 199"):
        StaticMartingaleConfig(
            trackers=[
                {
                    "tracker_id": "cusum",
                    "betting_function": "power",
                    "alarm_statistic": "cusum",
                    "threshold_config": {"mode": "automatic"},
                },
                {
                    "tracker_id": "sr",
                    "betting_function": "power",
                    "alarm_statistic": "shiryaev_roberts",
                    "threshold_config": {"mode": "automatic"},
                },
            ],
            automatic_threshold_calibration={
                "false_alarm_probability": 0.01,
                "horizon": 10,
                "simulation_count": 100,
            },
        )

    with pytest.raises(ValidationError, match="computationally large"):
        StaticMartingaleConfig(
            trackers=[
                {
                    "tracker_id": "oversized-mixture",
                    "betting_function": "simple_mixture",
                    "alarm_statistic": "cusum",
                    "threshold_config": {"mode": "automatic"},
                    "n_grid": 10_000,
                }
            ],
            automatic_threshold_calibration={
                "false_alarm_probability": 0.1,
                "horizon": 1_000,
                "simulation_count": 101,
            },
        )


def test_static_baseline_rejects_removed_fdr_config():
    with pytest.raises(ValidationError, match="fdr_config"):
        StaticBaselineConfig(fdr_config={})
