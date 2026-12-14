import time
from functools import lru_cache

from fastapi_mail import ConnectionConfig, FastMail, MessageSchema, MessageType

from ..config.email import get_email_settings
from ..config.logs import (
    log_performance,
    log_security_event,
    logger,
    redact_email,
)
from ..schemas.alarms import Alarm


class EmailNotificationsDisabledError(RuntimeError):
    """Raised when interactive mail delivery is attempted while email is disabled."""


@lru_cache(maxsize=1)
def get_mail_config() -> ConnectionConfig:
    """Create and cache FastMail connection config."""
    settings = get_email_settings()
    if not settings.EMAIL_NOTIFICATIONS_ENABLED:
        raise EmailNotificationsDisabledError(
            "Email notifications are disabled (EMAIL_NOTIFICATIONS_ENABLED=false)."
        )
    return ConnectionConfig(
        MAIL_USERNAME=settings.EMAIL_USERNAME,
        MAIL_PASSWORD=settings.EMAIL_PASSWORD.get_secret_value(),
        MAIL_FROM=settings.EMAIL_FROM,
        MAIL_PORT=settings.SMTP_PORT,
        MAIL_SERVER=settings.SMTP_SERVER,
        MAIL_SSL_TLS=settings.MAIL_SSL_TLS,
        MAIL_STARTTLS=settings.MAIL_STARTTLS,
        USE_CREDENTIALS=settings.USE_CREDENTIALS,
        VALIDATE_CERTS=settings.VALIDATE_CERTS,
    )


def reset_mail_runtime_caches() -> None:
    """Clear mail runtime caches for tests/tooling."""
    get_mail_config.cache_clear()


async def send_password_reset_email(email: str, token: str):
    start_time = time.time()
    settings = get_email_settings()
    reset_link = f"{settings.FRONTEND_BASE_URL}/reset-password#token={token}"

    try:
        message = MessageSchema(
            subject="Password Reset",
            recipients=[email],
            body=f"To reset your password, please click the following link:"
            f"\n\n{reset_link}\n\nIf you didn't request this, "
            f"you can ignore this email.",
            subtype=MessageType.plain,
        )
        fm = FastMail(get_mail_config())
        await fm.send_message(message)

        logger.info(
            "event=mail.password_reset_sent recipient=%s",
            redact_email(email),
        )
        log_security_event(
            "password_reset_email_sent", email, {"type": "password_reset"}
        )
        log_performance("send_password_reset_email", start_time)

    except Exception as e:
        logger.error(
            "event=mail.password_reset_send_failed recipient=%s error=%s",
            redact_email(email),
            str(e),
            exc_info=True,
        )
        log_security_event("password_reset_email_failed", email, {"error": str(e)})
        raise


def _alarm_line(alarm: Alarm, base_url: str) -> str:
    source = alarm.device_label or "An unknown device"
    readings = ", ".join(alarm.reading_labels.values()) or "readings not recorded"
    raised = "a monitor" if alarm.monitor_id else "a member, by hand"
    return (
        f"- {alarm.timestamp.isoformat()}: {source}, {readings}\n"
        f"  {alarm.alarm_type} {alarm.value:g}, raised by {raised}\n"
        f"  {base_url}/anomalies/{alarm.alarm_id}"
    )


def alarm_email(alarms: list[Alarm], total: int) -> tuple[str, str]:
    """Subject and body naming new alarms by catalogue name, oldest first.

    ``total`` counts every new alarm; ``alarms`` are the ones listed.
    """
    base_url = get_email_settings().FRONTEND_BASE_URL.rstrip("/")
    sources = {alarm.device_label or "an unknown device" for alarm in alarms}
    noun = "alarm" if total == 1 else "alarms"
    subject = (
        f"{total} new {noun} on {sources.pop()}"
        if len(sources) == 1
        else f"{total} new {noun} on {len(sources)} devices"
    )
    lines = [_alarm_line(alarm, base_url) for alarm in alarms]
    if total > len(alarms):
        lines.append(f"\nAnd {total - len(alarms)} more.")
    body = (
        f"Aberration recorded {total} new {noun}:\n\n"
        + "\n".join(lines)
        + f"\n\nReview every alarm in Reporting: {base_url}/anomalies\n"
    )
    return subject, body


async def send_alarms_email(alarms: list[Alarm], total: int) -> None:
    """Tell the configured alert recipients about new alarms in one email."""
    start_time = time.time()
    settings = get_email_settings()
    recipients = settings.anomaly_alert_recipients_list
    if not settings.EMAIL_NOTIFICATIONS_ENABLED or not recipients:
        logger.info(
            "event=mail.alarms_skipped alarm_count=%s reason=notifications_disabled",
            total,
        )
        return
    subject, body = alarm_email(alarms, total)
    message = MessageSchema(
        subject=subject,
        recipients=recipients,
        body=body,
        subtype=MessageType.plain,
    )
    await FastMail(get_mail_config()).send_message(message)
    logger.warning(
        "event=mail.alarms_sent alarm_count=%s recipient_count=%s",
        total,
        len(recipients),
    )
    log_performance("send_alarms_email", start_time)


async def send_invitation_email(email: str, token: str):
    settings = get_email_settings()
    link = f"{settings.FRONTEND_BASE_URL.rstrip('/')}/register#token={token}"
    message = MessageSchema(
        subject="Your aberration invitation",
        recipients=[email],
        body="You have been invited to this organization's aberration installation.\n\n"
        f"Choose your password: {link}\n\nThis link expires in 48 hours.",
        subtype=MessageType.plain,
    )
    await FastMail(get_mail_config()).send_message(message)
