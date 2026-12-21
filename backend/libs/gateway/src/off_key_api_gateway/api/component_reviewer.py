"""Anthropic-backed automated reviewer for component promotion requests."""

import asyncio
import logging
from functools import lru_cache

import anthropic
from off_key_core.config.assistant import AssistantSettings, get_assistant_settings
from off_key_domain.services.components.reviewer import (
    REVIEW_SYSTEM_PROMPT,
    ComponentReviewRequest,
    ReviewOutcome,
    build_review_prompt,
    parse_review_decision,
    review_size_deferral,
)

logger = logging.getLogger(__name__)

REVIEW_TIMEOUT_SECONDS = 30.0
REVIEW_MAX_TOKENS = 512


class AnthropicComponentReviewer:
    """Reviews tested components using the configured assistant model."""

    def __init__(self, settings: AssistantSettings):
        self._settings = settings
        key = settings.ANTHROPIC_API_KEY.get_secret_value()
        self._client = anthropic.AsyncAnthropic(api_key=key) if key else None

    async def review(self, request: ComponentReviewRequest) -> ReviewOutcome:
        if deferral := review_size_deferral(request):
            return deferral
        if self._client is None:
            return ReviewOutcome(
                decision=None,
                decided_by=None,
                note=(
                    "No reviewer model is configured (set ANTHROPIC_API_KEY); "
                    "a member decides this request."
                ),
            )
        model = self._settings.ASSISTANT_MODEL
        try:
            async with asyncio.timeout(REVIEW_TIMEOUT_SECONDS):
                response = await self._client.messages.create(
                    model=model,
                    max_tokens=REVIEW_MAX_TOKENS,
                    system=REVIEW_SYSTEM_PROMPT,
                    messages=[
                        {"role": "user", "content": build_review_prompt(request)}
                    ],
                )
        except Exception as exc:
            logger.warning(
                "event=component_reviewer.failed component=%s target=%s error=%s",
                request.name,
                request.target,
                type(exc).__name__,
            )
            return ReviewOutcome(
                decision=None,
                decided_by=None,
                note=(
                    f"The reviewer agent could not complete its review "
                    f"({type(exc).__name__}); a member decides this request."
                ),
            )
        text = "".join(
            block.text
            for block in response.content
            if isinstance(block, anthropic.types.TextBlock)
        )
        return parse_review_decision(text, model)


@lru_cache(maxsize=1)
def get_component_reviewer() -> AnthropicComponentReviewer:
    return AnthropicComponentReviewer(get_assistant_settings())
