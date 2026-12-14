"""Shared pure recording policy evaluator used by both pull and push ingestion."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from off_key_core.schemas.collection_policy import (
    DEFAULT_INGEST_MAX_FUTURE_SECONDS,
    DEFAULT_INGEST_MAX_PAST_SECONDS,
    SUPPORTED_COLLECTION_MODES,
    CollectionPolicy,
)

PolicyAction = Literal["reject", "state_only", "record", "sample"]


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Single canonical outcome for whether and how an observation enters storage."""

    action: PolicyAction
    reason: str | None = None


class RecordingPolicyEvaluator:
    """Decides uniformly across MQTT, HTTP pull, HTTP push, and OTLP intake."""

    def __init__(
        self,
        *,
        max_past_seconds: float = DEFAULT_INGEST_MAX_PAST_SECONDS,
        max_future_seconds: float = DEFAULT_INGEST_MAX_FUTURE_SECONDS,
    ) -> None:
        self.max_past = timedelta(seconds=max(0.0, max_past_seconds))
        self.max_future = timedelta(seconds=max(0.0, max_future_seconds))

    def evaluate(
        self,
        *,
        protocol: str,
        policy: CollectionPolicy,
        event_time: datetime,
        received_at: datetime,
        collection_enabled: bool = True,
        is_snapshot: bool = False,
    ) -> PolicyDecision:
        if not collection_enabled:
            return PolicyDecision(action="reject", reason="collection_disabled")
        if policy.mode == "off":
            return PolicyDecision(action="reject", reason="recording_disabled")
        allowed = SUPPORTED_COLLECTION_MODES.get(protocol, ())
        if policy.mode not in allowed:
            return PolicyDecision(action="reject", reason="unsupported_policy")

        event_utc = event_time.astimezone(UTC)
        received_utc = received_at.astimezone(UTC)
        if event_utc > received_utc + self.max_future:
            return PolicyDecision(action="reject", reason="timestamp_in_future")
        if event_utc < received_utc - self.max_past:
            return PolicyDecision(action="reject", reason="timestamp_too_old")

        if is_snapshot:
            return PolicyDecision(action="state_only")
        if policy.mode == "sample":
            return PolicyDecision(action="sample")
        return PolicyDecision(action="record")
