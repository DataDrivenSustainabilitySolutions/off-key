"""Secrets left at an example file's placeholder must stop a service from starting."""

from pathlib import Path

import pytest
from off_key_core.config.database import DatabaseSettings
from off_key_core.config.validation import check_secret
from off_key_core.demo.settings import DemoSettings
from off_key_forecast.config.config import ForecastSettings
from off_key_mqtt_radar.config.runtime import RadarCheckpointSettings
from pydantic import ValidationError

from tests.support.env import DATABASE_ENVIRONMENT, set_auth_env

ROOT = Path(__file__).resolve().parents[3]
STRONG = "4f9c0b6e2d8a17f35c4e9b0a6d2f8c1e"


def _example(name: str) -> dict[str, str]:
    lines = (ROOT / name).read_text().splitlines()
    pairs = (line.split("=", 1) for line in lines if "=" in line and line[0] != "#")
    return {key: value for key, value in pairs}


APPLIANCE = _example(".env.appliance.example")


@pytest.mark.parametrize(
    "value",
    [
        "CHANGE_ME_JWT_SECRET_AT_LEAST_32_CHARS",
        "change-me-local-signing-secret-000000",
        "please-ChangeMe-before-production-use",
        "REPLACE_ME_with_a_random_value_0123456",
    ],
)
def test_jwt_secret_rejects_placeholders(monkeypatch, value):
    from off_key_core.config.auth import get_auth_settings

    set_auth_env(monkeypatch)
    monkeypatch.setenv("JWT_SECRET", value)

    with pytest.raises(ValidationError, match="placeholder"):
        get_auth_settings()


def test_jwt_secret_rejects_a_repeated_character(monkeypatch):
    from off_key_core.config.auth import get_auth_settings

    set_auth_env(monkeypatch)
    monkeypatch.setenv("JWT_SECRET", "ab" * 20)

    with pytest.raises(ValidationError, match="not random enough"):
        get_auth_settings()


def test_generated_secrets_pass():
    assert check_secret("JWT_SECRET", STRONG, min_length=32) == STRONG


def test_appliance_example_secrets_are_all_rejected(monkeypatch):
    from off_key_core.config.auth import get_auth_settings

    set_auth_env(monkeypatch)
    monkeypatch.setenv("JWT_SECRET", APPLIANCE["JWT_SECRET"])
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        get_auth_settings()

    with pytest.raises(ValidationError, match="POSTGRES_PASSWORD"):
        DatabaseSettings(
            **{
                **DATABASE_ENVIRONMENT,
                "POSTGRES_PASSWORD": APPLIANCE["POSTGRES_PASSWORD"],
            }
        )

    with pytest.raises(ValidationError, match="RADAR_CHECKPOINT_SECRET"):
        RadarCheckpointSettings(
            ENVIRONMENT="production",
            RADAR_CHECKPOINT_SECRET=APPLIANCE["RADAR_CHECKPOINT_SECRET"],
        )


def test_local_example_secrets_are_not_placeholders(monkeypatch):
    from off_key_core.config.auth import get_auth_settings

    local = _example(".env.example")
    set_auth_env(monkeypatch)
    monkeypatch.setenv("JWT_SECRET", local["JWT_SECRET"])

    get_auth_settings()
    DatabaseSettings(
        **{**DATABASE_ENVIRONMENT, "POSTGRES_PASSWORD": local["POSTGRES_PASSWORD"]}
    )
    RadarCheckpointSettings(
        ENVIRONMENT="development",
        RADAR_CHECKPOINT_SECRET=local["RADAR_CHECKPOINT_SECRET"],
    )


def test_production_checkpoint_secret_must_be_long_and_random():
    with pytest.raises(ValidationError, match="at least 32"):
        RadarCheckpointSettings(
            ENVIRONMENT="production", RADAR_CHECKPOINT_SECRET="super-secret"
        )
    settings = RadarCheckpointSettings(
        ENVIRONMENT="production", RADAR_CHECKPOINT_SECRET=STRONG
    )
    assert settings.checkpoint_secret_bytes == STRONG.encode()


def test_optional_tokens_reject_placeholders():
    with pytest.raises(ValidationError, match="FORECAST_API_TOKEN"):
        ForecastSettings(
            FORECAST_API_TOKEN="CHANGE_ME_generate_with_openssl_rand_hex_32"
        )
    with pytest.raises(ValidationError, match="DEMO_VIEWER_PASSWORD"):
        DemoSettings(DEMO_VIEWER_PASSWORD="CHANGE_ME_generate_with_openssl_rand_hex_32")
    assert ForecastSettings(FORECAST_API_TOKEN=STRONG).FORECAST_API_TOKEN
