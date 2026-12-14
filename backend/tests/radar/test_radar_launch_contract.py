"""Pin the TACTIC-to-RADAR launch so refactors cannot drift it.

TACTIC writes a ``MonitorLaunch`` into the workload row and RADAR validates the
same model from its standard input. Its fingerprint is persisted per monitor and
in workload labels, so a change to what it covers makes running monitors look
reconfigured.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from off_key_core.schemas.radar import RadarStartConfig
from off_key_core.schemas.radar_launch import MonitorLaunch, RadarLimits
from off_key_domain.config.config import TacticSettings
from off_key_domain.services.orchestration.radar_launch import (
    build_monitor_launch,
)
from off_key_radar.config.config import (
    PIPELINE_HEARTBEAT_INTERVAL_CAP,
    RadarConfig,
    radar_config,
)

from tests.support.form_pipeline import form_launch
from tests.support.pipelines import minimal_static_execution

MODULE = "off_key_domain.services.orchestration.radar_launch"
GOLDEN_FINGERPRINTS = {
    "static": "9b15071ecb9d5d84270c385e014640962ca1484d2c4d625634b3b934038becb8",
    # The explicit library version changes with every Aberrant upgrade.
    "adaptive": "71601c7ad219bd966059a0b1aa73044e6fd033328ab8f0ab448b17e3bc6ab78f",
    "pipeline": "62f321bae3422bf0dc619197f7bab81a2fed8a5cd6f9fa13e5a3a47d49c8ebfd",
}


def _static_config():
    return form_launch(
        service_name="radar-static",
        topics=["telemetry/c1/L1", "telemetry/c1/L2"],
        performance_config={
            "sensor_key_strategy": "leaf",
            "minimum_hold_seconds": 20.0,
        },
        monitoring={
            "strategy": "static_baseline",
            "model_type": "pyod_iforest",
            "model_params": {"n_estimators": 100},
            "training_window_size": 120,
            "calibration_window_size": 30,
        },
        runtime_image="ghcr.io/example/radar@sha256:" + "a" * 64,
    )


def _adaptive_config():
    return form_launch(
        service_name="radar-adaptive",
        topics=["telemetry/charger-1/L1"],
        monitoring={
            "strategy": "adaptive_stream",
            "model_type": "aberrant_online_isolation_forest",
            "model_params": {"n_trees": 2},
            "training_window_size": 1200,
            "calibration_window_size": 360,
        },
    )


def _pipeline_config():
    return RadarStartConfig(
        service_name="radar-pipeline",
        topics=["telemetry/entity/a"],
        pipeline=minimal_static_execution(),
    )


CONFIGS = {
    "static": _static_config,
    "adaptive": _adaptive_config,
    "pipeline": _pipeline_config,
}


def _launch(config, *, service_id="svc-golden", lifecycle_version=1):
    settings = SimpleNamespace(config=SimpleNamespace(radar_defaults=RadarLimits()))
    with patch(f"{MODULE}.get_tactic_settings", return_value=settings):
        return build_monitor_launch(
            service_id=service_id,
            lifecycle_version=lifecycle_version,
            collection_fingerprint="collection",
            config=config,
            validate_params=False,
        )


@pytest.mark.parametrize("name", CONFIGS)
def test_radar_runs_exactly_what_tactic_launched(name):
    config = CONFIGS[name]().model_copy(update={"shadow": True})
    launch = _launch(config)

    # The pool hands the row's JSON to the child unchanged.
    runtime = radar_config(MonitorLaunch.model_validate_json(launch.model_dump_json()))

    assert (runtime.service_id, runtime.lifecycle_version) == ("svc-golden", 1)
    assert runtime.pipeline == config.pipeline
    assert runtime.shadow is True
    assert runtime.timing() == config.performance_config.timing()
    assert runtime.sensor_key_strategy == config.performance_config.sensor_key_strategy
    limits = RadarLimits().model_dump()
    # Pipeline workers report at least this often, whatever the default.
    limits["health_check_interval"] = min(
        limits["health_check_interval"], PIPELINE_HEARTBEAT_INTERVAL_CAP
    )
    for name, value in limits.items():
        assert getattr(runtime, name) == value, name


def test_limits_are_declared_once():
    """TACTIC's settings, its defaults and RADAR's runtime share one default."""
    tactic_fields = TacticSettings.model_fields
    for name, field in RadarLimits.model_fields.items():
        assert tactic_fields[f"TACTIC_RADAR_DEFAULT_{name.upper()}"].default == (
            field.default
        ), name
        assert RadarConfig.model_fields[name].default == field.default, name


def test_a_launch_names_only_what_the_child_reads():
    """Anything the child does not read would be a setting nobody applies."""
    read = set(RadarConfig.model_fields) | {"kind", "performance", "limits"}
    # TACTIC's own: which pool runs it, and what the bound readings and revisions were.
    read |= {
        "runtime_image",
        "collection_fingerprint",
        "catalogue_revision",
        "collection_revision",
    }

    assert not set(MonitorLaunch.model_fields) - read
    assert not set(RadarLimits.model_fields) - set(RadarConfig.model_fields)


@pytest.mark.parametrize("name", CONFIGS)
def test_launch_fingerprint_is_unchanged(name):
    launch = _launch(CONFIGS[name]())

    assert launch.fingerprint() == GOLDEN_FINGERPRINTS[name], (
        "The RADAR launch changed. Running monitors would look reconfigured: "
        + launch.model_dump_json(indent=1)
    )


@pytest.mark.parametrize("name", CONFIGS)
def test_the_fingerprint_covers_behaviour_not_identity(name):
    config = CONFIGS[name]()
    launch = _launch(config)

    assert _launch(config, service_id="other", lifecycle_version=7).fingerprint() == (
        launch.fingerprint()
    )
    # Taking a monitor live is a change of its configuration, and so is a
    # catalogue silence limit.
    shadow = _launch(config.model_copy(update={"shadow": True}))
    key = config.pipeline.bindings[0].input_key
    silenced = _launch(config.model_copy(update={"silence_after_seconds": {key: 60}}))
    fingerprints = {launch.fingerprint(), shadow.fingerprint(), silenced.fingerprint()}
    assert len(fingerprints) == 3


def _reverse_keys(value):
    if isinstance(value, dict):
        return {key: _reverse_keys(value[key]) for key in sorted(value, reverse=True)}
    if isinstance(value, list):
        return [_reverse_keys(item) for item in value]
    return value


@pytest.mark.parametrize("name", CONFIGS)
def test_the_fingerprint_ignores_how_storage_orders_keys(name):
    """PostgreSQL JSONB reorders object keys; a stored launch keeps its fingerprint."""
    launch = _launch(CONFIGS[name]())
    stored = MonitorLaunch.model_validate(_reverse_keys(launch.model_dump(mode="json")))

    assert stored.fingerprint() == launch.fingerprint()


def test_a_silence_limit_names_a_bound_input():
    config = _pipeline_config()
    with pytest.raises(ValueError, match="Silence limits must name bound input"):
        RadarStartConfig.model_validate(
            config.model_dump() | {"silence_after_seconds": {"nope": 60}}
        )


def test_a_reading_without_a_silence_limit_leaves_it_out():
    from off_key_core.schemas.system import SystemStream

    stream = SystemStream(id="r", label="R", connection_id="c", topic="t")
    assert "max_silence_seconds" not in stream.model_dump(mode="json")
    assert "max_silence_seconds" not in stream.model_dump(mode="json", by_alias=True)


def test_radar_looks_back_as_far_as_core_accepts(monkeypatch):
    """RADAR's log lookback comes from core's intake bound, not its own environment."""
    from off_key_domain.config.system_live import get_system_live_settings

    monkeypatch.setenv("INGEST_MAX_PAST_SECONDS", "7200")
    get_system_live_settings.cache_clear()
    try:
        launch = _launch(CONFIGS["pipeline"]())
    finally:
        get_system_live_settings.cache_clear()

    runtime = radar_config(MonitorLaunch.model_validate_json(launch.model_dump_json()))

    assert runtime.log_max_lateness_seconds == 7200.0


def test_a_launch_without_the_lookback_is_refused():
    launch = _launch(CONFIGS["pipeline"]()).model_dump(mode="json")
    del launch["log_max_lateness_seconds"]

    with pytest.raises(ValueError, match="log_max_lateness_seconds"):
        MonitorLaunch.model_validate(launch)
