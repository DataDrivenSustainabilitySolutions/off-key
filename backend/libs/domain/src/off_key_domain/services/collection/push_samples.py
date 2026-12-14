"""Typed push samples, parsed once from request JSON or OTLP before ingestion."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class PushSample:
    """One pushed value, addressed by reading id or by its catalogue topic.

    ``topic`` is the reading's topic in the catalogue: a metric name,
    ``service/metric``, or an OTLP series key with its resource and attributes.
    """

    reading_id: str | None
    topic: str | None
    value: object
    has_value: bool
    timestamp: object = None


@dataclass(frozen=True, slots=True)
class RejectedPushSample:
    """A pushed item already known to be unusable, and why."""

    reason: str


PushItem = PushSample | RejectedPushSample


def _text(raw: object) -> str | None:
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def parse_push_item(raw: object) -> PushItem:
    """Read one element of a `/v1/ingest` body; never trusts unknown keys."""
    if not isinstance(raw, dict):
        return RejectedPushSample("invalid_sample")
    timestamp = raw.get("timestamp")
    has_value = "value" in raw
    value = raw.get("value")
    if "reading_id" in raw and raw["reading_id"] is not None:
        reading_id = _text(raw["reading_id"])
        if reading_id is None:
            return RejectedPushSample("invalid_reading_id")
        return PushSample(reading_id, None, value, has_value, timestamp)
    metric = _text(raw.get("metric"))
    if metric is None:
        return RejectedPushSample("missing_reading_or_metric")
    service = _text(raw.get("service_name"))
    topic = f"{service}/{metric}" if service else metric
    return PushSample(None, topic, value, has_value, timestamp)


def canonical_item(item: PushItem) -> dict[str, object]:
    """A stable JSON-ready form of an item for idempotency hashing."""
    if isinstance(item, RejectedPushSample):
        return {"rejected": item.reason}
    timestamp = item.timestamp
    return {
        "reading_id": item.reading_id,
        "topic": item.topic,
        "value": item.value if item.has_value else None,
        "has_value": item.has_value,
        "timestamp": timestamp.isoformat()
        if isinstance(timestamp, datetime)
        else timestamp,
    }
