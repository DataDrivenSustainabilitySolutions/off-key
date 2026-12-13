"""Use cases for telemetry data queries."""

import math
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from off_key_core.config.logs import logger
from off_key_core.models.reading_profile import (
    RECENT_VALUES,
    bucket_width,
    profile_reading,
)
from off_key_core.schemas.devices import MeasurementHistory, ReadingProfile

from ...errors import ValidationError
from ...repositories import TelemetryRepository


class TelemetryQueryService:
    """Application-level telemetry query use cases."""

    def __init__(self, repository: TelemetryRepository):
        self._repository = repository

    async def get_telemetry_data(
        self,
        *,
        reading_id: str,
        limit: int,
        after_timestamp: datetime | None,
        after_created: datetime | None,
        after_event_timestamp: datetime | None,
        paginated: bool,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        records = await self._repository.list_data(
            reading_id=reading_id,
            limit=limit,
            after_timestamp=after_timestamp,
            after_created=after_created,
            after_event_timestamp=after_event_timestamp,
        )

        logger.debug(
            "event=tactic.telemetry_read reading_id=%s count=%s",
            reading_id,
            len(records),
        )

        formatted = [
            {
                "timestamp": timestamp.isoformat(),
                "value": value,
                "created": (created or timestamp).isoformat(),
                "received_at": (received_at or created or timestamp).isoformat(),
            }
            for timestamp, value, created, received_at in records
        ]

        if not paginated:
            return formatted

        return {
            "data": formatted,
            "pagination": {
                "limit": limit,
                "has_more": len(formatted) == limit,
                "next_cursor": (
                    {
                        "created": formatted[-1]["created"],
                        "timestamp": formatted[-1]["timestamp"],
                    }
                    if formatted
                    else None
                ),
            },
        }

    async def get_telemetry_range(
        self,
        *,
        reading_id: str,
        start: datetime | None,
        end: datetime | None,
        buckets: int,
        view: Literal["auto", "raw"] | None = None,
        window_ms: int | None = None,
    ) -> list[dict[str, Any]] | MeasurementHistory:
        """Return a downsampled view of stored history; no start means all of it."""
        end = end or datetime.now(UTC)
        if start is not None and start >= end:
            raise ValidationError("Telemetry range start must precede its end")
        if start is None:
            start = await self._repository.first_timestamp(reading_id=reading_id)
            # A stored series that begins after the requested end has nothing to show.
            if start is None or start > end:
                return (
                    MeasurementHistory(representation="raw", points=[]) if view else []
                )
            if start == end:
                start = end - timedelta(seconds=1)
        if view is not None:
            return await self._repository.history(
                reading_id=reading_id,
                start=start,
                end=end,
                buckets=buckets,
                view=view,
                window_ms=window_ms,
            )
        records = await self._repository.list_range(
            reading_id=reading_id,
            start=start,
            end=end,
            buckets=buckets,
        )
        logger.debug(
            "event=tactic.telemetry_range_read reading_id=%s count=%s",
            reading_id,
            len(records),
        )
        return [
            {"timestamp": timestamp.isoformat(), "value": value}
            for timestamp, value in records
        ]

    async def get_reading_profile(
        self, *, reading_id: str, days: int
    ) -> ReadingProfile:
        """What a reading looked like over its last days, from two bounded reads."""
        end = datetime.now(UTC)
        start = end - timedelta(days=days)
        extremes = await self._repository.list_range(
            reading_id=reading_id,
            start=start,
            end=end,
            buckets=math.ceil((end - start) / bucket_width(start, end)),
        )
        newest = await self._repository.list_data(
            reading_id=reading_id,
            limit=RECENT_VALUES,
            after_timestamp=None,
            after_created=None,
            after_event_timestamp=None,
        )
        return profile_reading(
            reading_id,
            start,
            end,
            extremes,
            [
                (
                    timestamp,
                    value
                    if isinstance(value, int | float) and not isinstance(value, bool)
                    else None,
                )
                for timestamp, value, _, _ in reversed(newest)
            ],
        )
