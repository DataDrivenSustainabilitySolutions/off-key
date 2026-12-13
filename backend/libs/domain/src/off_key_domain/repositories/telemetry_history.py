"""Bounded chart views calculated from recorded measurements, never extrema.

Means and extremes of long ranges come from the minute and hour rollups.
"""

from datetime import UTC, datetime, timedelta
from math import ceil, log10
from typing import Literal

from off_key_core.db.models import Telemetry
from off_key_core.db.rollups import ROLLUPS, SECONDS
from off_key_core.schemas.devices import (
    MeasurementBucket,
    MeasurementHistory,
    MeasurementSummary,
)
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

# Original readings per mean bucket: a pixel column is about a third of a bucket.
RAW_COLUMNS_PER_BUCKET = 3
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TIMEOUT = "15s"


def history_interval(span_ms: float, buckets: int, minimum_ms: int | None) -> int:
    """Readable intervals with a stable epoch origin across live refreshes."""
    target = max(1, span_ms / buckets, minimum_ms or 0)
    intervals = (
        1,
        2,
        5,
        10,
        20,
        50,
        100,
        200,
        500,
        1000,
        2000,
        5000,
        10000,
        15000,
        30000,
        60000,
        120000,
        300000,
        600000,
        900000,
        1800000,
        3600000,
        7200000,
        21600000,
        43200000,
        86400000,
    )
    for interval in intervals:
        if interval >= target:
            return interval
    magnitude = 10 ** int(log10(target / 86400000))
    return ceil(target / (86400000 * magnitude)) * 86400000 * magnitude


def summary_sources(
    start: datetime, end: datetime, interval_ms: int
) -> list[tuple[str, datetime, datetime, bool]]:
    """Where each part of ``[start, end]`` is summarized from, coarsest possible.

    A rollup serves only the whole buckets inside the range, and only when the
    interval is a multiple of its width, so every interval sums whole rollup
    buckets and gives the same statistics as the original readings. The ragged
    ends are read from the original readings. Each entry is ``(source, low,
    high, high_inclusive)``.
    """
    usable = [rollup for rollup in ROLLUPS if interval_ms % rollup.width_ms == 0]
    edges: list[tuple[str, datetime, datetime]] = []
    for rollup in usable:
        width = timedelta(milliseconds=rollup.width_ms)
        low = EPOCH + -((EPOCH - start) // width) * width
        high = EPOCH + ((end - EPOCH) // width) * width
        if low >= high:
            break
        edges.append((rollup.view, low, high))
    if not edges:
        return [("telemetry", start, end, True)]
    parts = [
        ("telemetry", start, edges[0][1], False),
        ("telemetry", edges[0][2], end, True),
    ]
    for (view, low, high), coarser in zip(edges, [*edges[1:], None], strict=True):
        if coarser is None:
            parts.append((view, low, high, False))
        else:
            parts.append((view, low, coarser[1], False))
            parts.append((view, coarser[2], high, False))
    return [part for part in parts if part[1] < part[2] or part[3]]


# Per source: what one row contributes, as (at, minimum, maximum, total, samples,
# first_at, last_at, first_pair, last_pair, low_pair, high_pair).
_RAW_COLUMNS = f"""
    timestamp, value, value, value, CAST(1 AS bigint), timestamp, timestamp,
    ARRAY[{SECONDS}, value], ARRAY[{SECONDS}, value],
    ARRAY[value, {SECONDS}], ARRAY[value, -{SECONDS}]
"""
_ROLLUP_COLUMNS = """
    bucket, CAST(minimum AS double precision), CAST(maximum AS double precision),
    CAST(total AS double precision), CAST(samples AS bigint), first_at, last_at,
    first_pair, last_pair, low_pair, high_pair
"""
_SUMMARY = """
    sum(total) / CAST(sum(samples) AS double precision), min(minimum), max(maximum),
    CAST(sum(samples) AS bigint), min(first_at), max(last_at)
"""
_EXTREMES = "min(first_pair), max(last_pair), min(low_pair), max(high_pair)"


def _sourced_query(
    sources: list[tuple[str, datetime, datetime, bool]], aggregates: str
):
    """Group the parts of a range, read from their sources, by epoch-aligned slot."""
    selects = []
    params: dict[str, object] = {}
    for index, (source, low, high, inclusive) in enumerate(sources):
        params[f"low{index}"], params[f"high{index}"] = low, high
        upper = "<=" if inclusive else "<"
        raw = source == "telemetry"
        at = "timestamp" if raw else "bucket"
        selects.append(
            f"""
            SELECT {_RAW_COLUMNS if raw else _ROLLUP_COLUMNS}
            FROM {source}
            WHERE reading_id = :reading_id
              {"AND value IS NOT NULL" if raw else ""}
              AND {at} >= :low{index} AND {at} {upper} :high{index}
            """
        )
    union = " UNION ALL ".join(selects)
    return (
        text(
            f"""
            SELECT date_bin(:width, at, :epoch) AS slot, {aggregates}
            FROM ({union}) AS parts (at, minimum, maximum, total, samples,
                first_at, last_at, first_pair, last_pair, low_pair, high_pair)
            GROUP BY slot
            ORDER BY slot
            """
        ),
        params,
    )


async def _grouped(
    session: AsyncSession,
    *,
    reading_id: str,
    start: datetime,
    end: datetime,
    interval_ms: int,
    aggregates: str,
):
    statement, params = _sourced_query(
        summary_sources(start, end, interval_ms), aggregates
    )
    return (
        await session.execute(
            statement,
            {
                **params,
                "reading_id": reading_id,
                "width": timedelta(milliseconds=interval_ms),
                "epoch": EPOCH,
            },
        )
    ).all()


async def read_history(
    session: AsyncSession,
    *,
    reading_id: str,
    start: datetime,
    end: datetime,
    buckets: int,
    view: Literal["auto", "raw"],
    window_ms: int | None,
) -> MeasurementHistory:
    # A chart read that runs long is cancelled, so retries cannot pile up and
    # hold every database connection.
    await session.execute(text(f"SET LOCAL statement_timeout = '{TIMEOUT}'"))
    interval_ms = history_interval(
        (end - start).total_seconds() * 1000, buckets, window_ms
    )
    width = timedelta(milliseconds=interval_ms)
    query = {"reading_id": reading_id}
    summaries = await _grouped(
        session,
        **query,
        start=start,
        end=end,
        interval_ms=interval_ms,
        aggregates=_SUMMARY,
    )
    if not summaries:
        return await _read_boolean_history(
            session,
            reading_id=reading_id,
            start=start,
            end=end,
            buckets=buckets,
        )
    count = sum(row[4] for row in summaries)
    first = min(row[5] for row in summaries)
    last = max(row[6] for row in summaries)
    result = MeasurementHistory(
        representation="raw",
        points=[],
        sample_count=count,
        extent=(first.isoformat(), last.isoformat()),
    )
    conditions = (
        Telemetry.reading_id == reading_id,
        Telemetry.value.is_not(None),
        Telemetry.timestamp >= start,
        Telemetry.timestamp <= end,
    )
    # Sparse views recover every original timestamp. An explicit averaging
    # window still applies to sparse numeric series.
    if view == "raw" or (window_ms is None and count <= buckets * 2):
        span_ms = (end - start).total_seconds() * 1000
        columns = buckets * RAW_COLUMNS_PER_BUCKET
        # Four readings per column draw the same line as every reading would.
        if view == "raw" and count > columns * 4:
            column_ms = history_interval(span_ms, columns, None)
            result.column_ms = column_ms
            columns = await _grouped(
                session,
                **query,
                start=start,
                end=end,
                interval_ms=column_ms,
                aggregates=_EXTREMES,
            )
            result.points = _thinned_readings(columns)
            return result
        rows = await session.execute(
            select(Telemetry.timestamp, Telemetry.value)
            .where(*conditions)
            .order_by(Telemetry.timestamp)
        )
        result.points = [
            MeasurementBucket(timestamp=time.isoformat(), value=value)
            for time, value in rows.all()
            if value is not None
        ]
        return result

    result.representation = "mean"
    result.interval_ms = interval_ms
    for time, mean, low, high, size, _, _ in summaries:
        left, right = max(time, start), min(time + width, end)
        result.points.append(
            MeasurementSummary(
                timestamp=(left + (right - left) / 2).isoformat(),
                value=mean,
                minimum=low,
                maximum=high,
                count=size,
                start=left.isoformat(),
                end=right.isoformat(),
            )
        )
    return result


_BOOL_SUMMARY = text("""
    SELECT count(*) AS size, min(timestamp) AS first, max(timestamp) AS last
    FROM telemetry
    WHERE reading_id = :reading_id
      AND value_bool IS NOT NULL
      AND timestamp >= :start
      AND timestamp <= :end
""")

_BOOL_EXTREMES = text("""
    SELECT
        date_bin(:width, timestamp, :epoch) AS bucket,
        min(ARRAY[
            EXTRACT(EPOCH FROM timestamp),
            CASE WHEN value_bool THEN 1.0 ELSE 0.0 END
        ]) AS first,
        max(ARRAY[
            EXTRACT(EPOCH FROM timestamp),
            CASE WHEN value_bool THEN 1.0 ELSE 0.0 END
        ]) AS last,
        min(ARRAY[
            CASE WHEN value_bool THEN 1.0 ELSE 0.0 END,
            EXTRACT(EPOCH FROM timestamp)
        ]) AS low,
        max(ARRAY[
            CASE WHEN value_bool THEN 1.0 ELSE 0.0 END,
            -EXTRACT(EPOCH FROM timestamp)
        ]) AS high
    FROM telemetry
    WHERE reading_id = :reading_id
      AND value_bool IS NOT NULL
      AND timestamp >= :start
      AND timestamp <= :end
    GROUP BY bucket
    ORDER BY bucket
""")


async def _read_boolean_history(
    session: AsyncSession,
    *,
    reading_id: str,
    start: datetime,
    end: datetime,
    buckets: int,
) -> MeasurementHistory:
    summary = (
        await session.execute(
            _BOOL_SUMMARY,
            {"reading_id": reading_id, "start": start, "end": end},
        )
    ).one()
    count, first, last = summary[0], summary[1], summary[2]
    if not count or first is None or last is None:
        return MeasurementHistory(representation="raw", points=[])
    result = MeasurementHistory(
        representation="raw",
        points=[],
        sample_count=int(count),
        extent=(first.isoformat(), last.isoformat()),
    )
    span_ms = (end - start).total_seconds() * 1000
    columns = buckets * RAW_COLUMNS_PER_BUCKET
    if count > columns * 4:
        column_ms = history_interval(span_ms, columns, None)
        result.column_ms = column_ms
        thinned = (
            await session.execute(
                _BOOL_EXTREMES,
                {
                    "reading_id": reading_id,
                    "start": start,
                    "end": end,
                    "width": timedelta(milliseconds=column_ms),
                    "epoch": EPOCH,
                },
            )
        ).all()
        result.points = _thinned_readings(thinned)
        return result
    rows = await session.execute(
        select(Telemetry.timestamp, Telemetry.value_bool)
        .where(
            Telemetry.reading_id == reading_id,
            Telemetry.value_bool.is_not(None),
            Telemetry.timestamp >= start,
            Telemetry.timestamp <= end,
        )
        .order_by(Telemetry.timestamp)
    )
    result.points = [
        MeasurementBucket(
            timestamp=ts.isoformat(),
            value=1.0 if flag else 0.0,
        )
        for ts, flag in rows.all()
        if flag is not None
    ]
    return result


def _thinned_readings(columns) -> list[MeasurementBucket]:
    """Each column's first, last, lowest and highest original reading (M4).

    Columns start at the epoch, so the client can tell them apart. Every point is
    a real reading with its own time and value: a line through them covers the
    same pixels as one through every reading, and no spike is lost. Arrays
    compare element by element, so ``[time, value]`` picks by time and
    ``[value, time]`` by value, the earliest reading winning a tie; the rollups
    keep the same four pairs per bucket, so a column sums them exactly.
    """
    readings: dict[float, float] = {}
    for _, first, last, low, high in columns:
        readings[first[0]] = first[1]
        readings[last[0]] = last[1]
        readings[low[1]] = low[0]
        readings[-high[1]] = high[0]
    return [
        MeasurementBucket(
            timestamp=datetime.fromtimestamp(seconds, UTC).isoformat(), value=reading
        )
        for seconds, reading in sorted(readings.items())
    ]
