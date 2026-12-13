"""Shared timestamp parsing for telemetry-producing and consuming services."""

from datetime import UTC, datetime
from math import isfinite

_MIN_EVENT_YEAR = 1970
_MAX_EVENT_YEAR = 2200


def as_utc(value: datetime) -> datetime:
    """Read a naive datetime as UTC and convert an aware one to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _validated_utc(dt: datetime) -> datetime:
    utc = as_utc(dt)
    if utc.year < _MIN_EVENT_YEAR or utc.year > _MAX_EVENT_YEAR:
        raise ValueError("Timestamp year is out of valid range")
    return utc


def _from_unix_number(numeric: float) -> datetime:
    if not isfinite(numeric):
        raise ValueError("Timestamp must be finite")
    magnitude = abs(numeric)
    if magnitude > 1e17:
        numeric /= 1_000_000_000.0
    elif magnitude > 1e14:
        numeric /= 1_000_000.0
    elif magnitude > 1e11:
        numeric /= 1_000.0
    return _validated_utc(datetime.fromtimestamp(numeric, tz=UTC))


def _from_string(raw: str) -> datetime:
    normalized = raw.strip()
    if not normalized:
        raise ValueError("Timestamp must not be empty")
    try:
        unix_value = float(normalized)
    except ValueError:
        unix_value = None
    if unix_value is not None:
        return _from_unix_number(unix_value)
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    return _validated_utc(datetime.fromisoformat(normalized))


def parse_event_timestamp(value: object) -> datetime:
    """Parse an ISO-8601 string, datetime, or Unix epoch (s/ms/us/ns) into UTC."""
    if isinstance(value, datetime):
        return _validated_utc(value)
    if isinstance(value, bool):
        raise ValueError("Timestamp must not be a boolean")
    if isinstance(value, int | float):
        return _from_unix_number(float(value))
    if isinstance(value, str):
        return _from_string(value)
    raise ValueError("Unsupported timestamp format")


def parse_utc_timestamp(value: object) -> datetime:
    """Parse a Unix timestamp or ISO-8601 value and normalize it to UTC."""
    return parse_event_timestamp(value)
