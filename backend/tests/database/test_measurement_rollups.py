"""Long chart ranges read the minute and hour rollups, with unchanged answers."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from off_key_core.db.models import Telemetry
from off_key_core.db.schema import bootstrap_schema
from off_key_tactic_middleware.repositories.telemetry_history import (
    EPOCH,
    TIMEOUT,
    read_history,
)
from sqlalchemy import delete, insert, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

STEP = timedelta(seconds=7)
BASE = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - (
    timedelta(days=4)
)


def readings() -> list[tuple[datetime, float]]:
    count = int(timedelta(days=3) / STEP)
    return [
        (BASE + index * STEP, float((index * 37) % 101) - 50) for index in range(count)
    ]


def expected(points, start, end, interval_ms):
    """The statistics the original readings give, per epoch-aligned interval."""
    width = timedelta(milliseconds=interval_ms)
    slots: dict[datetime, list[tuple[datetime, float]]] = {}
    for time, value in points:
        if start <= time <= end:
            slots.setdefault(EPOCH + (time - EPOCH) // width * width, []).append(
                (time, value)
            )
    return [
        (
            len(rows),
            min(v for _, v in rows),
            max(v for _, v in rows),
            sum(v for _, v in rows) / len(rows),
        )
        for _, rows in sorted(slots.items())
    ]


# Ragged ends exercise the original readings, the minute and the hour rollup.
START = BASE + timedelta(minutes=10, seconds=13)
END = BASE + timedelta(days=3) - timedelta(minutes=7, seconds=2)


def stored(disposable_database) -> list[tuple[datetime, float]]:
    """Readings the rollups hold, while most of them are gone from telemetry."""
    with disposable_database.begin() as connection:
        bootstrap_schema(connection)
    points = readings()
    with disposable_database.begin() as connection:
        connection.execute(
            insert(Telemetry),
            [
                {
                    "charger_id": "rollup",
                    "type": "power",
                    "timestamp": time,
                    "value": value,
                    "data_source": "test",
                }
                for time, value in points
            ]
            + [
                {
                    "charger_id": "rollup",
                    "type": "power",
                    "data_source": "test",
                    "timestamp": BASE + timedelta(hours=5, seconds=3),
                    "value": None,
                },
                {
                    "charger_id": "rollup",
                    "type": "other",
                    "data_source": "test",
                    "timestamp": BASE + timedelta(hours=5),
                    "value": 1e9,
                },
            ],
        )
    with disposable_database.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as connection:
        for view in ("telemetry_1m", "telemetry_1h"):
            connection.execute(
                text(f"CALL refresh_continuous_aggregate('{view}', NULL, NULL)")
            )
    with disposable_database.begin() as connection:
        # Rows the rollups already hold; a raw read would now miss them.
        connection.execute(
            delete(Telemetry).where(
                Telemetry.timestamp >= BASE + timedelta(hours=2),
                Telemetry.timestamp < BASE + timedelta(days=2),
            )
        )

    return points


async def history_of(disposable_database, **options):
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    try:
        async with AsyncSession(engine) as session:
            return await read_history(
                session,
                charger_id="rollup",
                telemetry_type="power",
                start=START,
                end=END,
                window_ms=None,
                **options,
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(("buckets", "interval_ms"), [(100, 3_600_000), (600, 600_000)])
async def test_long_ranges_read_rollups_with_the_same_statistics(
    disposable_database, buckets, interval_ms
):
    points = stored(disposable_database)
    history = await history_of(disposable_database, buckets=buckets, view="auto")

    want = expected(points, START, END, interval_ms)
    assert history.representation == "mean"
    assert history.interval_ms == interval_ms
    assert history.sample_count == sum(count for count, *_ in want)
    inside = [time for time, _ in points if START <= time <= END]
    assert history.extent == (inside[0].isoformat(), inside[-1].isoformat())
    got = [
        (point.count, point.minimum, point.maximum, point.value)
        for point in history.points
    ]
    assert [row[:3] for row in got] == [row[:3] for row in want]
    assert [row[3] for row in got] == pytest.approx([row[3] for row in want])


def extremes(points, start, end, column_ms):
    """Each column's first, last, lowest and highest reading, earliest on ties."""
    width = timedelta(milliseconds=column_ms)
    columns: dict[datetime, list[tuple[datetime, float]]] = {}
    for time, value in points:
        if start <= time <= end:
            columns.setdefault(EPOCH + (time - EPOCH) // width * width, []).append(
                (time, value)
            )
    chosen = {
        time: value
        for rows in columns.values()
        for time, value in (
            rows[0],
            rows[-1],
            min(rows, key=lambda row: (row[1], row[0])),
            min(rows, key=lambda row: (-row[1], row[0])),
        )
    }
    return [(time.isoformat(), value) for time, value in sorted(chosen.items())]


@pytest.mark.asyncio
async def test_a_long_raw_view_reads_the_same_extremes_from_rollups(
    disposable_database,
):
    points = stored(disposable_database)
    history = await history_of(disposable_database, buckets=100, view="raw")

    assert history.column_ms == 900_000
    assert [(point.timestamp, point.value) for point in history.points] == extremes(
        points, START, END, history.column_ms
    )


@pytest.mark.asyncio
async def test_a_history_read_is_cancelled_once_it_runs_long(disposable_database):
    stored(disposable_database)
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    try:
        async with AsyncSession(engine) as session:
            await read_history(
                session,
                charger_id="rollup",
                telemetry_type="power",
                start=START,
                end=END,
                buckets=100,
                view="raw",
                window_ms=None,
            )
            limit = await session.scalar(text("SHOW statement_timeout"))
    finally:
        await engine.dispose()
    assert limit == TIMEOUT


@pytest.mark.asyncio
async def test_a_partly_filled_rollup_still_answers_every_reading(
    disposable_database,
):
    with disposable_database.begin() as connection:
        bootstrap_schema(connection)
    points = readings()
    with disposable_database.begin() as connection:
        connection.execute(
            insert(Telemetry),
            [
                {
                    "charger_id": "rollup",
                    "type": "power",
                    "timestamp": time,
                    "value": value,
                    "data_source": "test",
                }
                for time, value in points
            ],
        )
    with disposable_database.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as connection:
        # The first policy run stops after one batch of a day, as an
        # interrupted backfill would.
        for view in ("telemetry_1m", "telemetry_1h"):
            job, config = connection.execute(
                text(
                    "SELECT job_id, config FROM timescaledb_information.jobs "
                    "WHERE hypertable_name = :view "
                    "AND proc_name = 'policy_refresh_continuous_aggregate'"
                ),
                {"view": view},
            ).one()
            size = 1440 if view == "telemetry_1m" else 24
            config.update(buckets_per_batch=size, max_batches_per_execution=1)
            connection.execute(
                text("SELECT alter_job(:job, config => CAST(:config AS jsonb))"),
                {"job": job, "config": json.dumps(config)},
            )
            connection.execute(text("CALL run_job(:job)"), {"job": job})

    history = await history_of(disposable_database, buckets=100, view="auto")

    want = expected(points, START, END, 3_600_000)
    assert history.sample_count == sum(count for count, *_ in want)
    assert [point.count for point in history.points] == [row[0] for row in want]
