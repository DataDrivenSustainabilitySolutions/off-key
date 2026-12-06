"""A monitor runs the launch the pool writes to its standard input."""

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from off_key_core.config import bootstrap
from off_key_core.schemas.radar_launch import RadarLimits
from off_key_mqtt_radar import __main__ as entrypoint
from off_key_mqtt_radar.service import RadarService

from tests.support.form_pipeline import form_monitor_launch


@pytest.fixture
def quiet_bootstrap(monkeypatch):
    monkeypatch.setattr(bootstrap, "load_env", lambda: None)
    monkeypatch.setattr(bootstrap, "load_yaml_config", lambda _: None)
    monkeypatch.setattr(bootstrap, "log_startup_logging_configuration", lambda _: None)


@pytest.mark.asyncio
async def test_the_service_runs_the_launch_read_from_standard_input(
    monkeypatch, quiet_bootstrap
):
    launch = form_monitor_launch(
        service_id="monitor-7",
        shadow=True,
        silence_after_seconds={"sine": 60},
        limits=RadarLimits(checkpoint_interval=500, db_batch_size=7),
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(launch.model_dump_json()))
    services = []

    def construct_service():
        services.append(RadarService())
        return SimpleNamespace(run=AsyncMock())

    monkeypatch.setattr(entrypoint, "get_radar_service", construct_service)

    await entrypoint.main()

    config = services[0].config
    assert config.service_id == "monitor-7"
    assert config.lifecycle_version == 1
    assert config.shadow is True
    assert config.silence_after_seconds == {"sine": 60}
    assert (config.checkpoint_interval, config.db_batch_size) == (500, 7)
    assert config.pipeline == launch.pipeline


@pytest.mark.asyncio
async def test_a_malformed_launch_stops_the_service_before_it_starts(
    monkeypatch, quiet_bootstrap
):
    monkeypatch.setattr("sys.stdin", io.StringIO('{"service_id": "monitor"}'))
    construct = AsyncMock()
    monkeypatch.setattr(entrypoint, "get_radar_service", construct)

    with pytest.raises(RuntimeError, match="RADAR service configuration"):
        await entrypoint.main()

    construct.assert_not_called()
