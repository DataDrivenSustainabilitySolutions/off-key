from functools import lru_cache

from pydantic import (
    EmailStr,
    SecretStr,
    TypeAdapter,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from off_key_core.config.validation import SECRETS_DIR

_RECIPIENTS_ADAPTER = TypeAdapter(list[EmailStr])


class EmailSettings(BaseSettings):
    """Email and notification settings."""

    model_config = SettingsConfigDict(
        secrets_dir=SECRETS_DIR,
        case_sensitive=True,
        extra="ignore",
        frozen=True,
    )

    EMAIL_NOTIFICATIONS_ENABLED: bool = True
    EMAIL_USERNAME: str = ""
    EMAIL_PASSWORD: SecretStr = SecretStr("")
    EMAIL_FROM: str = ""
    FRONTEND_BASE_URL: str
    SMTP_SERVER: str = ""
    SMTP_PORT: int = 587
    MAIL_STARTTLS: bool = True
    MAIL_SSL_TLS: bool = False
    USE_CREDENTIALS: bool = False
    VALIDATE_CERTS: bool = True
    ANOMALY_ALERT_RECIPIENTS: str = ""

    @field_validator("ANOMALY_ALERT_RECIPIENTS")
    @classmethod
    def validate_anomaly_alert_recipients(cls, value: str) -> str:
        recipients = [email.strip() for email in value.split(",") if email.strip()]
        if not recipients:
            return ""
        validated = _RECIPIENTS_ADAPTER.validate_python(recipients)
        return ",".join(str(email) for email in validated)

    @model_validator(mode="after")
    def check_email_configuration(self) -> "EmailSettings":
        if self.MAIL_STARTTLS and self.MAIL_SSL_TLS:
            raise ValueError("MAIL_STARTTLS and MAIL_SSL_TLS are mutually exclusive")
        if self.EMAIL_NOTIFICATIONS_ENABLED:
            if not self.ANOMALY_ALERT_RECIPIENTS:
                raise ValueError(
                    "ANOMALY_ALERT_RECIPIENTS must include at least one email"
                )
            if not self.SMTP_SERVER.strip():
                raise ValueError(
                    "SMTP_SERVER must be set when EMAIL_NOTIFICATIONS_ENABLED is true"
                )
            if not self.EMAIL_FROM.strip():
                raise ValueError(
                    "EMAIL_FROM must be set when EMAIL_NOTIFICATIONS_ENABLED is true"
                )
        return self

    @property
    def anomaly_alert_recipients_list(self) -> list[str]:
        recipients = [
            email.strip()
            for email in self.ANOMALY_ALERT_RECIPIENTS.split(",")
            if email.strip()
        ]
        if not recipients:
            return []
        return [str(email) for email in _RECIPIENTS_ADAPTER.validate_python(recipients)]


# Cache parsed secrets once per process; tests clear explicitly between env changes.
@lru_cache(maxsize=1)
def get_email_settings() -> EmailSettings:
    """Return cached email settings."""
    return EmailSettings()
