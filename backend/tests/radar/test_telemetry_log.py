"""The telemetry log a monitor reads: order, position and replay after restart."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.migrate import apply_migrations
from off_key_radar.telemetry_log import LogClock, TelemetryLogReader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.radar_pool import eventually

pytestmark = pytest.mark.radar_integration

# Inside telemetry retention, whose job would otherwise drop the rows mid-test.
START = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)


@pytest_asyncio.fixture
async def log_database(disposable_database):
    """A migrated log whose TimescaleDB jobs never run; only tests change chunks."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)
        connection.execute(
            text(
                "SELECT alter_job(job_id, scheduled => false)"
                " FROM timescaledb_information.jobs WHERE job_id >= 1000"
            )
        )
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def append(sessions, rows):
    """Append rows as the collector does: one transaction under the log lock."""
    async with sessions() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        for reading, offset, value in rows:
            await session.execute(
                text(
                    "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                    " VALUES (:reading, :timestamp, :timestamp, :value)"
                ),
                {
                    "reading": reading,
                    "timestamp": START + timedelta(seconds=offset),
                    "value": value,
                },
            )
        await session.commit()


def reader(sessions, readings, **options):
    """A reader of these readings."""
    return TelemetryLogReader(
        sessions,
        readings,
        clock=LogClock(),
        poll_seconds=0.01,
        **options,
    )


async def drain(log, handled, count):
    async def done():
        return len(handled) >= count

    await log.start()
    try:
        await eventually(done, within=10, interval=0.01)
    finally:
        await log.stop()


def test_a_reader_reads_at_least_one_reading():
    with pytest.raises(ValueError, match="at least one reading"):
        reader(None, [])


async def test_reader_hands_over_its_own_streams_in_log_order(log_database):
    await append(log_database, [("a-x", 0, 1.0), ("other-x", 0, 9.0)])
    log = reader(log_database, ["a-x", "a-y"], batch_size=2)
    await log.place(0)
    await append(log_database, [("a-y", 1, 2.0), ("a-x", 2, 3.0)])
    handled = []

    async def handle(reading):
        handled.append((reading.reading_id, reading.value))
        # The monitor's clock follows the time the reading was received.
        assert log.clock() == reading.received_at.timestamp()
        log.record_processed(reading.log_seq)

    log.set_handler(handle)
    await drain(log, handled, 3)
    assert handled == [("a-x", 1.0), ("a-y", 2.0), ("a-x", 3.0)]
    assert log.position == log.cursor
    assert log.get_health_status()["status"] == "healthy"


async def test_new_monitor_starts_after_the_newest_row(log_database):
    await append(log_database, [("a-x", 0, 1.0), ("a-x", 1, 2.0)])
    log = reader(log_database, ["a-x"])
    await log.place(None)
    await append(log_database, [("a-x", 2, 3.0)])
    handled = []

    async def handle(reading):
        handled.append(reading.value)

    log.set_handler(handle)
    await drain(log, handled, 1)
    assert handled == [3.0]


async def test_restart_replays_every_reading_after_the_saved_position(log_database):
    """Readings processed after the checkpoint, and those logged while the
    monitor was down, are all handed to its successor exactly once."""
    await append(log_database, [("a-x", offset, offset) for offset in range(3)])
    first = reader(log_database, ["a-x"])
    await first.place(0)
    handled = []
    checkpoint = None

    async def handle(reading):
        nonlocal checkpoint
        handled.append(reading.value)
        first.record_processed(reading.log_seq)
        if len(handled) == 1:
            checkpoint = first.position

    first.set_handler(handle)
    await drain(first, handled, 3)
    # The monitor crashes after the third reading, with its checkpoint at the
    # first; two more readings arrive while it is down.
    await append(log_database, [("a-x", offset, offset) for offset in (3, 4)])

    successor = reader(log_database, ["a-x"])
    await successor.place(checkpoint)
    replayed = []

    async def replay(reading):
        replayed.append(reading.value)

    successor.set_handler(replay)
    await drain(successor, replayed, 4)
    assert replayed == [1.0, 2.0, 3.0, 4.0]


async def test_a_large_backlog_is_read_in_batches_without_loss(log_database):
    log = reader(log_database, ["a-x"], batch_size=7)
    await log.place(0)
    await append(log_database, [("a-x", offset, offset) for offset in range(50)])
    handled = []
    sampled = []

    async def handle(reading):
        value = reading.value
        handled.append(value)
        if reading.sample:
            sampled.append(value)

    log.set_handler(handle)
    await drain(log, handled, 50)
    assert handled == [float(offset) for offset in range(50)]
    # The last reading of each read refreshes the monitor's observation.
    assert sampled == [float(offset) for offset in (*range(6, 50, 7), 49)]


async def test_every_reading_of_the_logs_tail_refreshes_the_observation(
    log_database,
):
    """The tail's last reading may form no step, so its earlier steps sample too."""
    log = reader(log_database, ["a-x"], batch_size=7)
    await log.place(0)
    await append(log_database, [("a-x", offset, offset) for offset in range(5)])
    handled = []
    sampled = []

    async def handle(reading):
        value = reading.value
        handled.append(value)
        if reading.sample:
            sampled.append(value)

    log.set_handler(handle)
    await drain(log, handled, 5)
    assert sampled == handled == [float(offset) for offset in range(5)]


async def test_positions_become_visible_in_commit_order(log_database):
    """A writer holding the lock delays every later position, so a reader never
    skips a smaller position that commits after a larger one."""
    log = reader(log_database, ["a-x"])
    await log.place(0)
    holder = log_database()
    session = await holder.__aenter__()
    try:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        await session.execute(
            text(
                "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                " VALUES ('a-x', :timestamp, :timestamp, 1)"
            ),
            {"timestamp": START},
        )
        later = asyncio.create_task(append(log_database, [("a-x", 1, 2.0)]))
        await asyncio.sleep(0.3)
        # The second writer waits for the lock; nothing is visible yet.
        assert not later.done()
        assert await log._read() == []
        await session.commit()
    finally:
        await holder.__aexit__(None, None, None)
    await later
    rows = await log._read()
    assert [row.value for row in rows] == [1.0, 2.0]
    assert rows[0].log_seq < rows[1].log_seq


async def test_read_failures_report_the_log_unavailable(log_database):
    def broken():
        raise RuntimeError("database gone")

    log = reader(broken, ["a-x"])
    log.cursor = log.position = 0

    async def handle(reading):
        raise AssertionError("nothing to hand over")

    log.set_handler(handle)
    await log.start()
    try:

        async def failed():
            return log.error_count

        await eventually(failed, within=10, interval=0.01)
        assert log.get_health_status()["reason"] == "log_unavailable"
    finally:
        await log.stop()


async def test_a_reading_logged_during_a_short_batch_keeps_its_receipt_time(
    log_database,
):
    """Only an empty read moves the clock to the wall clock; a reading that
    commits while the batch before it is processed is judged when received."""
    log = reader(log_database, ["a-x"])
    await log.place(0)
    await append(log_database, [("a-x", 0, 1.0)])
    clocks = []

    async def handle(reading):
        if not clocks:
            await append(log_database, [("a-x", 2, 2.0)])
        clocks.append((log.clock(), reading.received_at.timestamp()))

    log.set_handler(handle)
    await drain(log, clocks, 2)
    assert [clock for clock, _ in clocks] == [received for _, received in clocks]


def _plan_chunks(node: dict) -> set[str]:
    names: set[str] = set()
    relation = node.get("Relation Name")
    if relation and relation.startswith("_hyper_"):
        names.add(relation)
    for child in node.get("Plans", ()):
        names |= _plan_chunks(child)
    return names


async def test_chunk_exclusion_prunes_older_chunks_on_read_and_head(log_database):
    """Bounded reads and recent-head checks skip historical daily chunks."""
    from off_key_radar.telemetry_log import _HEAD_RECENT, _READ_BOUNDED
    from sqlalchemy import bindparam

    now = datetime.now(UTC).replace(microsecond=0)
    async with log_database() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        for day_age in (4, 3, 2, 1, 0):
            await session.execute(
                text(
                    "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                    " VALUES ('chunk-r', :timestamp, :timestamp, :value)"
                ),
                {"timestamp": now - timedelta(days=day_age), "value": float(day_age)},
            )
        await session.commit()

    async with log_database() as session:
        total_chunks = await session.scalar(
            text(
                "SELECT count(*) FROM timescaledb_information.chunks "
                "WHERE hypertable_schema = 'public' AND hypertable_name = 'telemetry'"
            )
        )
        assert total_chunks == 5

        explain_read_stmt = text(
            f"EXPLAIN (FORMAT JSON) {_READ_BOUNDED.text}"
        ).bindparams(bindparam("readings", expanding=True))
        explain_read = await session.scalar(
            explain_read_stmt,
            {
                "readings": ["chunk-r"],
                "position": 0,
                "since": now - timedelta(hours=1),
                "limit": 500,
            },
        )
        read_chunks = _plan_chunks(explain_read[0]["Plan"])
        assert 1 <= len(read_chunks) <= 2

        explain_head_stmt = text(
            f"EXPLAIN (FORMAT JSON) {_HEAD_RECENT.text}"
        ).bindparams(bindparam("readings", expanding=True))
        explain_head = await session.scalar(
            explain_head_stmt,
            {"readings": ["chunk-r"], "since": now - timedelta(hours=24)},
        )
        head_chunks = _plan_chunks(explain_head[0]["Plan"])
        assert 1 <= len(head_chunks) <= 2


async def test_backlog_reader_replays_multi_day_history_without_skipping(log_database):
    """A monitor catching up on a multi-day backlog anchors its floor to its own
    watermark rather than wall-clock now(), so zero backlog rows are skipped."""
    now = datetime.now(UTC).replace(microsecond=0)
    async with log_database() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        first_seq = None
        for day_age in (4, 3, 2, 1, 0):
            seq = await session.scalar(
                text(
                    "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                    " VALUES ('backlog-r', :timestamp, :timestamp, :value)"
                    " RETURNING log_seq"
                ),
                {"timestamp": now - timedelta(days=day_age), "value": float(day_age)},
            )
            if first_seq is None:
                first_seq = seq
        await session.commit()

    log = reader(log_database, ["backlog-r"])
    await log.place(first_seq, watermark_timestamp=now - timedelta(days=4))
    seen = []

    async def handle(reading):
        seen.append(reading.value)
        log.record_processed(reading.log_seq, reading.received_at)

    log.set_handler(handle)
    await drain(log, seen, 4)
    assert seen == [3.0, 2.0, 1.0, 0.0]
    assert log.processed_watermark() == now


async def test_late_reading_within_max_lateness_is_still_read(log_database):
    """Out-of-order rows within max_lateness_seconds of the watermark are delivered."""
    now = datetime.now(UTC).replace(microsecond=0)
    async with log_database() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        first_seq = await session.scalar(
            text(
                "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                " VALUES ('late-r', :timestamp, :timestamp, 1.0) RETURNING log_seq"
            ),
            {"timestamp": now},
        )
        await session.commit()

    log = reader(log_database, ["late-r"], max_lateness_seconds=3600.0)
    await log.place(first_seq, watermark_timestamp=now)

    # A late reading arrives 30 minutes behind the watermark (within 1h lateness).
    async with log_database() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        await session.execute(
            text(
                "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                " VALUES ('late-r', :timestamp, :timestamp, 2.0)"
            ),
            {"timestamp": now - timedelta(minutes=30)},
        )
        await session.commit()

    seen = []

    async def handle(reading):
        seen.append(reading.value)

    log.set_handler(handle)
    await drain(log, seen, 1)
    assert seen == [2.0]


async def test_dropped_chunk_ahead_of_watermark_records_retention_gap(log_database):
    """If retention or storage cap drops chunks past a saved watermark, the reader
    records a coverage gap explicitly and resumes cleanly from surviving data."""
    now = datetime.now(UTC).replace(microsecond=0)
    async with log_database() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        old_seq = await session.scalar(
            text(
                "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                " VALUES ('gap-r', :timestamp, :timestamp, 10.0) RETURNING log_seq"
            ),
            {"timestamp": now - timedelta(days=5)},
        )
        await session.execute(
            text(
                "INSERT INTO telemetry (reading_id, timestamp, received_at, value)"
                " VALUES ('gap-r', :timestamp, :timestamp, 20.0)"
            ),
            {"timestamp": now},
        )
        await session.commit()

    async with log_database() as session:
        await session.execute(
            text("SELECT drop_chunks('telemetry', older_than => INTERVAL '2 days')")
        )
        await session.commit()

    log = reader(log_database, ["gap-r"])
    await log.place(old_seq, watermark_timestamp=now - timedelta(days=5))
    health = log.get_health_status()
    assert health["status"] == "degraded"
    assert health["reason"] == "coverage_gap"
    assert health["coverage"]["has_gaps"] is True
    assert health["coverage"]["last_gap_reason"] == "telemetry_retention_gap"

    seen = []

    async def handle(reading):
        seen.append(reading.value)

    log.set_handler(handle)
    await drain(log, seen, 1)
    assert seen == [20.0]
