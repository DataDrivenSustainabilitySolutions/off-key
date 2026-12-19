from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from off_key_core.config.validation import SECRETS_DIR


class AssistantSettings(BaseSettings):
    """The assistant the server runs for design conversations.

    Without an Anthropic API key there is no hosted assistant; members connect
    an agent of their own instead.
    """

    model_config = SettingsConfigDict(
        secrets_dir=SECRETS_DIR,
        case_sensitive=True,
        extra="ignore",
        frozen=True,
    )

    ANTHROPIC_API_KEY: SecretStr = SecretStr("")
    ASSISTANT_MODEL: str = "claude-opus-5-5"
    ASSISTANT_EFFORT: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    # Model turns one reply may take, each with its tool calls, before it stops.
    ASSISTANT_MAX_STEPS: int = 40
    # A run that has not finished by then counts as stopped, e.g. by a restart.
    ASSISTANT_RUN_MINUTES: int = 20


@lru_cache(maxsize=1)
def get_assistant_settings() -> AssistantSettings:
    return AssistantSettings()
