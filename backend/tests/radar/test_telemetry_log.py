"""The telemetry log a monitor reads: order, position and replay after restart."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.migrate import apply_migrations
from off_key_mqtt_radar.telemetry_log import LogClock, TelemetryLogReader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.radar_pool import eventually

pytestmark = pytest.mark.radar_integration

START = datetime(2026, 11, 1, 12, tzinfo=UTC)


@pytest_asyncio.fixture
async def log_database(disposable_database):
    with disposable_database.begin() as connection:
        apply_migrations(connection)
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
                    "INSERT INTO telemetry (reading_id, timestamp, value)"
                    " VALUES (:reading, :timestamp, :value)"
                ),
                {
                    "reading": reading,
                    "timestamp": START + timedelta(seconds=offset),
                    "value": value,
                },
            )
        await session.commit()


def reader(sessions, readings, **options):
    """A reader of these readings, each handed over under its accepted topic."""
    return TelemetryLogReader(
        sessions,
        {reading: f"telemetry/{reading}" for reading in readings},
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

    async def handle(message):
        handled.append((message.topic, message.get_json_payload()["value"]))
        # The monitor's clock follows the time the reading was received.
        assert log.clock() == message.timestamp.timestamp()
        log.record_processed(message.log_seq)

    log.set_message_handler(handle)
    await drain(log, handled, 3)
    assert handled == [
        ("telemetry/a-x", 1.0),
        ("telemetry/a-y", 2.0),
        ("telemetry/a-x", 3.0),
    ]
    assert log.position == log.cursor
    assert log.get_health_status()["status"] == "healthy"


async def test_new_monitor_starts_after_the_newest_row(log_database):
    await append(log_database, [("a-x", 0, 1.0), ("a-x", 1, 2.0)])
    log = reader(log_database, ["a-x"])
    await log.place(None)
    await append(log_database, [("a-x", 2, 3.0)])
    handled = []

    async def handle(message):
        handled.append(message.get_json_payload()["value"])

    log.set_message_handler(handle)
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

    async def handle(message):
        nonlocal checkpoint
        handled.append(message.get_json_payload()["value"])
        first.record_processed(message.log_seq)
        if len(handled) == 1:
            checkpoint = first.position

    first.set_message_handler(handle)
    await drain(first, handled, 3)
    # The monitor crashes after the third reading, with its checkpoint at the
    # first; two more readings arrive while it is down.
    await append(log_database, [("a-x", offset, offset) for offset in (3, 4)])

    successor = reader(log_database, ["a-x"])
    await successor.place(checkpoint)
    replayed = []

    async def replay(message):
        replayed.append(message.get_json_payload()["value"])

    successor.set_message_handler(replay)
    await drain(successor, replayed, 4)
    assert replayed == [1.0, 2.0, 3.0, 4.0]


async def test_a_large_backlog_is_read_in_batches_without_loss(log_database):
    log = reader(log_database, ["a-x"], batch_size=7)
    await log.place(0)
    await append(log_database, [("a-x", offset, offset) for offset in range(50)])
    handled = []
    sampled = []

    async def handle(message):
        value = message.get_json_payload()["value"]
        handled.append(value)
        if message.sample:
            sampled.append(value)

    log.set_message_handler(handle)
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

    async def handle(message):
        value = message.get_json_payload()["value"]
        handled.append(value)
        if message.sample:
            sampled.append(value)

    log.set_message_handler(handle)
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
                "INSERT INTO telemetry (reading_id, timestamp, value)"
                " VALUES ('a-x', :timestamp, 1)"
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

    async def handle(message):
        raise AssertionError("nothing to hand over")

    log.set_message_handler(handle)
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

    async def handle(message):
        if not clocks:
            await append(log_database, [("a-x", 2, 2.0)])
        clocks.append((log.clock(), message.timestamp.timestamp()))

    log.set_message_handler(handle)
    await drain(log, clocks, 2)
    assert [clock for clock, _ in clocks] == [received for _, received in clocks]
