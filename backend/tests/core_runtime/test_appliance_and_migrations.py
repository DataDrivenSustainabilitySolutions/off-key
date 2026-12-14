"""Appliance configuration, the email toggle and Compose key delivery."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from aberration_core import cli as core_cli
from aberration_core.roles import SchemaStartup, parse_roles
from off_key_core.config.email import get_email_settings
from off_key_core.schemas.alarms import Alarm
from off_key_core.utils import mail
from pydantic import ValidationError

from tests.support.env import EMAIL_ENVIRONMENT, set_environment

REPO_ROOT = Path(__file__).resolve().parents[3]


def _render_compose(compose_file: Path, env_file: Path) -> dict:
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(env_file),
            "-f",
            str(compose_file),
            "config",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_appliance_example_env_passes_core_config_validation(monkeypatch):
    """compose.appliance.yml + .env.appliance.example passes once secrets are set."""
    model = _render_compose(
        REPO_ROOT / "compose.appliance.yml",
        REPO_ROOT / ".env.appliance.example",
    )
    core_env = model["services"]["core"]["environment"]
    for key, value in core_env.items():
        if value is not None:
            monkeypatch.setenv(key, str(value))

    # Example CHANGE_ME placeholders must be refused at startup.
    specs = core_cli._validation_specs(parse_roles("all"), schema=SchemaStartup.APPLY)
    spec_map = dict(specs)
    with pytest.raises(ValueError, match="placeholder"):
        spec_map["database"]()

    # Once an operator replaces placeholders with generated secrets, every
    # core config validator passes (even with empty ANOMALY_ALERT_RECIPIENTS).
    monkeypatch.setenv("POSTGRES_PASSWORD", "f9a1c3e5b7d902468ace13579bdf2468")
    monkeypatch.setenv("JWT_SECRET", "a1b2c3d4e5f60718293a4b5c6d7e8f90")
    for _name, loader in specs:
        loader()


def test_appliance_and_local_compose_deliver_credential_encryption_keys():
    """Both compose.appliance.yml and docker-compose.yml must pass KEK vars to core."""
    appliance = yaml.safe_load((REPO_ROOT / "compose.appliance.yml").read_text())
    local = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())

    appliance_env = appliance["services"]["core"]["environment"]
    assert "CREDENTIAL_ENCRYPTION_KEY" in appliance_env
    assert "CREDENTIAL_ENCRYPTION_KEY_PREVIOUS" in appliance_env
    assert "SYSTEM_ALLOW_UNRESTRICTED_SOURCES" in appliance_env

    tactic_env = local["x-tactic-env"]
    assert "CREDENTIAL_ENCRYPTION_KEY" in tactic_env
    assert "CREDENTIAL_ENCRYPTION_KEY_PREVIOUS" in tactic_env
    assert "SYSTEM_ALLOW_UNRESTRICTED_SOURCES" in tactic_env


@pytest.mark.asyncio
async def test_email_notifications_disabled_allows_empty_recipients_and_skips_alerts(
    monkeypatch,
):
    """Disabled email notifications allow empty SMTP/recipients and skip alarm mail."""
    set_environment(monkeypatch, EMAIL_ENVIRONMENT)
    monkeypatch.setenv("EMAIL_NOTIFICATIONS_ENABLED", "false")
    monkeypatch.setenv("ANOMALY_ALERT_RECIPIENTS", "")
    monkeypatch.setenv("SMTP_SERVER", "")
    monkeypatch.setenv("EMAIL_FROM", "")

    settings = get_email_settings()
    assert settings.EMAIL_NOTIFICATIONS_ENABLED is False
    assert settings.anomaly_alert_recipients_list == []

    # Sending an alarm email returns cleanly without invoking FastMail.
    send = AsyncMock()
    monkeypatch.setattr(mail.FastMail, "send_message", send)
    alarm = Alarm(
        alarm_id="a-1",
        device_id="dev-1",
        device_label="Pump 1",
        alarm_type="anomaly",
        value=42.0,
        timestamp="2026-12-13T12:00:00Z",
        reading_ids=["r-1"],
        reading_labels={"r-1": "Temperature"},
        multivariate=False,
    )
    await mail.send_alarms_email([alarm], 1)
    send.assert_not_awaited()

    # Interactive mail config fails closed with a clear disabled error.
    with pytest.raises(mail.EmailNotificationsDisabledError):
        mail.get_mail_config()

    # Malformed recipients are still rejected even when disabled.
    get_email_settings.cache_clear()
    monkeypatch.setenv("ANOMALY_ALERT_RECIPIENTS", "not-an-email")
    with pytest.raises(ValidationError):
        get_email_settings()
