"""One email tells the alert recipients about new alarms by catalogue name."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from off_key_core.schemas.alarms import Alarm
from off_key_core.utils import mail

from tests.support.env import EMAIL_ENVIRONMENT, set_environment


def alarm(alarm_id: str, device: str | None, monitor: str | None = "m") -> Alarm:
    return Alarm(
        alarm_id=alarm_id,
        timestamp=datetime(2026, 12, 13, 12, tzinfo=UTC),
        device_id=device,
        device_label=device,
        reading_ids=["flow"] if device else [],
        reading_labels={"flow": "Flow"} if device else {},
        multivariate=False,
        alarm_type="spike",
        value=3.0,
        monitor_id=monitor,
    )


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    set_environment(monkeypatch, EMAIL_ENVIRONMENT)
    monkeypatch.setenv("ANOMALY_ALERT_RECIPIENTS", "a@example.com,b@example.com")
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://aberration.example/")


def test_the_subject_names_the_device_or_counts_devices():
    assert mail.alarm_email([alarm("1", "Pump 1")], 1)[0] == "1 new alarm on Pump 1"
    subject, body = mail.alarm_email(
        [alarm("1", "Pump 1"), alarm("2", None, monitor=None)], 2
    )
    assert subject == "2 new alarms on 2 devices"
    assert "Pump 1, Flow" in body and "raised by a monitor" in body
    assert "An unknown device, readings not recorded" in body
    assert "raised by a member, by hand" in body
    assert "https://aberration.example/anomalies/2" in body
    assert body.rstrip().endswith("https://aberration.example/anomalies")


@pytest.mark.asyncio
async def test_new_alarms_go_to_every_alert_recipient_in_one_email(monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(mail.FastMail, "send_message", send)

    await mail.send_alarms_email([alarm("1", "Pump 1")], 1)

    [message] = [call.args[0] for call in send.await_args_list]
    assert [recipient.email for recipient in message.recipients] == [
        "a@example.com",
        "b@example.com",
    ]
    assert message.subject == "1 new alarm on Pump 1"
