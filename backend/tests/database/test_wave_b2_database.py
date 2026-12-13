"""Wave B2 live TimescaleDB tests: compressed migration 021, rollups, APIs, log."""

from datetime import UTC, datetime, timedelta

import pytest
from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.migrate import apply_migrations, migration_files
from off_key_core.db.models import CollectionState, Telemetry
from off_key_domain.repositories.data import TelemetryRepository
from off_key_domain.repositories.telemetry_history import read_history
from off_key_domain.services.collection.models import (
    CollectionStateUpdate,
    CollectionWriteItem,
    TelemetryRecord,
)
from off_key_domain.services.collection.writer import TelemetryWriter
from off_key_mqtt_radar.coverage import CoverageTracker
from off_key_mqtt_radar.telemetry_log import LogClock, TelemetryLogReader
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.postgres


def test_migration_021_succeeds_on_already_compressed_telemetry_chunk(
    disposable_database,
):
    """Metadata-only nullable ALTER TABLE in 021 must work on compressed chunks."""
    pre_021 = {name: sql for name, sql in migration_files().items() if name < "021_"}
    with disposable_database.begin() as connection:
        apply_migrations(connection, migrations=pre_021)
        # Match pre-021 production schema (bootstrap_schema reflects current ORM).
        connection.execute(
            text(
                "ALTER TABLE telemetry "
                "DROP COLUMN IF EXISTS received_at, "
                "DROP COLUMN IF EXISTS value_bool, "
                "DROP COLUMN IF EXISTS value_text"
            )
        )
        connection.execute(
            text("ALTER TABLE collection_state DROP COLUMN IF EXISTS event_time")
        )

    old_ts = datetime.now(UTC).replace(microsecond=0) - timedelta(days=3)
    with disposable_database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO telemetry (reading_id, timestamp, value) "
                "VALUES ('r-old', :ts, 12.5)"
            ),
            {"ts": old_ts},
        )
    with disposable_database.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as connection:
        chunk = connection.scalar(
            text(
                "SELECT show_chunks('telemetry', older_than => INTERVAL '1 day') "
                "LIMIT 1"
            )
        )
        assert chunk is not None
        connection.execute(text("SELECT compress_chunk(:chunk)"), {"chunk": chunk})
        is_compressed = connection.scalar(
            text(
                "SELECT is_compressed FROM timescaledb_information.chunks "
                "WHERE hypertable_name = 'telemetry' LIMIT 1"
            )
        )
        assert is_compressed is True

    # Now apply migration 021 on top of the compressed hypertable
    with disposable_database.begin() as connection:
        result = apply_migrations(connection)
        assert "021_wave_b2_event_time_and_discrete_streams.sql" in result["applied"]

    with disposable_database.begin() as connection:
        row = connection.execute(
            text(
                "SELECT value, value_bool, value_text, received_at "
                "FROM telemetry WHERE reading_id = 'r-old'"
            )
        ).one()
        assert row == (12.5, None, None, None)


@pytest.mark.asyncio
async def test_discrete_rows_rollups_read_apis_and_log_reader(disposable_database):
    """Mixed numeric + boolean + text rows flow through rollups, APIs, and RADAR."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)
        connection.execute(
            text(
                "SELECT alter_job(job_id, scheduled => false) "
                "FROM timescaledb_information.jobs "
                "WHERE proc_name = 'policy_refresh_continuous_aggregate'"
            )
        )

    # Historical window well outside the continuous-aggregate policy window and
    # with scheduled refresh jobs disabled so manual refresh never races.
    base = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(days=10)
    with disposable_database.begin() as connection:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": TELEMETRY_LOG_LOCK}
        )
        connection.execute(
            insert(Telemetry),
            [
                {
                    "reading_id": "r-num",
                    "timestamp": base + timedelta(seconds=10),
                    "received_at": base + timedelta(seconds=25),
                    "value": 100.0,
                    "value_bool": None,
                    "value_text": None,
                },
                {
                    "reading_id": "r-num",
                    "timestamp": base + timedelta(seconds=40),
                    "received_at": base + timedelta(seconds=45),
                    "value": 120.0,
                    "value_bool": None,
                    "value_text": None,
                },
                {
                    "reading_id": "r-bool",
                    "timestamp": base + timedelta(seconds=15),
                    "received_at": base + timedelta(seconds=20),
                    "value": None,
                    "value_bool": False,
                    "value_text": None,
                },
                {
                    "reading_id": "r-bool",
                    "timestamp": base + timedelta(seconds=35),
                    "received_at": base + timedelta(seconds=40),
                    "value": None,
                    "value_bool": True,
                    "value_text": None,
                },
                {
                    "reading_id": "r-text",
                    "timestamp": base + timedelta(seconds=20),
                    "received_at": base + timedelta(seconds=50),
                    "value": None,
                    "value_bool": None,
                    "value_text": "running",
                },
            ],
        )

    # telemetry_1m only summarizes numeric rows (WHERE value IS NOT NULL)
    with disposable_database.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as connection:
        connection.execute(
            text("CALL refresh_continuous_aggregate('telemetry_1m', :start, :end)"),
            {
                "start": base - timedelta(minutes=5),
                "end": base + timedelta(minutes=5),
            },
        )
        rollup_ids = {
            row[0]
            for row in connection.execute(
                text("SELECT DISTINCT reading_id FROM telemetry_1m")
            ).all()
        }
        assert rollup_ids == {"r-num"}

    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as session:
            repo = TelemetryRepository(session)

            # list_data returns typed scalars + distinct received_at
            num_rows = await repo.list_data(
                reading_id="r-num",
                limit=10,
                after_timestamp=None,
                after_created=None,
                after_event_timestamp=None,
            )
            assert [(v, ts, rx) for ts, v, _, rx in num_rows] == [
                (120.0, base + timedelta(seconds=40), base + timedelta(seconds=45)),
                (100.0, base + timedelta(seconds=10), base + timedelta(seconds=25)),
            ]

            bool_rows = await repo.list_data(
                reading_id="r-bool",
                limit=10,
                after_timestamp=None,
                after_created=None,
                after_event_timestamp=None,
            )
            assert [v for _, v, _, _ in bool_rows] == [True, False]

            text_rows = await repo.list_data(
                reading_id="r-text",
                limit=10,
                after_timestamp=None,
                after_created=None,
                after_event_timestamp=None,
            )
            assert [v for _, v, _, _ in text_rows] == ["running"]
            assert text_rows[0][3] == base + timedelta(seconds=50)

            # first_timestamp finds discrete streams too
            assert await repo.first_timestamp(reading_id="r-bool") == base + timedelta(
                seconds=15
            )
            assert await repo.first_timestamp(reading_id="r-text") == base + timedelta(
                seconds=20
            )

            # read_history returns 0.0 / 1.0 raw step points for boolean streams
            history = await read_history(
                session,
                reading_id="r-bool",
                start=base,
                end=base + timedelta(minutes=2),
                buckets=60,
                view="auto",
                window_ms=None,
            )
            assert history.representation == "raw"
            assert history.sample_count == 2
            assert [(p.timestamp, p.value) for p in history.points] == [
                ((base + timedelta(seconds=15)).isoformat(), 0.0),
                ((base + timedelta(seconds=35)).isoformat(), 1.0),
            ]

        # TelemetryLogReader reads numeric + boolean + text rows in event-time order
        clock = LogClock()
        coverage = CoverageTracker()
        log_reader = TelemetryLogReader(
            sessions,
            ["r-num", "r-bool", "r-text"],
            clock=clock,
            coverage=coverage,
            out_of_order_seconds=30.0,
        )
        await log_reader.place(0)
        rows = await log_reader._read()
        delivered = []

        async def handle(item):
            delivered.append(
                (item.reading_id, item.value, item.effective_event_at, item.received_at)
            )
            log_reader.record_processed(item.log_seq, item.effective_event_at)

        log_reader.set_handler(handle)
        for row in rows:
            await log_reader._hand_over(row)
        # Flush remaining buffered items via idle clock
        await log_reader._advance_idle_clock((base + timedelta(seconds=90)).timestamp())

        # Delivered in exact event_at order across all three typed streams
        assert [(rid, val) for rid, val, _, _ in delivered] == [
            ("r-num", 100.0),
            ("r-bool", False),
            ("r-text", "running"),
            ("r-bool", True),
            ("r-num", 120.0),
        ]
        # Distinct received_at preserved on delivered readings
        text_delivered = next(item for item in delivered if item[0] == "r-text")
        assert text_delivered[2] == base + timedelta(seconds=20)
        assert text_delivered[3] == base + timedelta(seconds=50)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_collection_state_keeps_the_newest_event_when_older_ones_arrive_late(
    disposable_database,
):
    """A late, older event never replaces the latest value, within or across batches."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    event = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    received = datetime.now(UTC)

    def item(value: float, event_at: datetime, received_at: datetime):
        return CollectionWriteItem(
            telemetry=TelemetryRecord(
                reading_id="r-late",
                timestamp=event_at,
                received_at=received_at,
                value=value,
                created=received_at,
            ),
            state=CollectionStateUpdate(
                reading_id="r-late",
                value=value,
                received_at=received_at,
                event_time=event_at,
                is_snapshot=False,
            ),
        )

    writer = TelemetryWriter(
        async_sessionmaker(engine, expire_on_commit=False),
        batch_size=10,
        batch_timeout=0.05,
    )
    try:
        await writer.start()
        try:
            await writer.write_item(item(2.0, event + timedelta(seconds=20), received))
            await writer.write_item(
                item(
                    1.0, event + timedelta(seconds=10), received + timedelta(seconds=1)
                )
            )
            await writer.drain()
            await writer.write_item(item(0.0, event, received + timedelta(seconds=2)))
            await writer.drain()
        finally:
            await writer.stop(drain=True)

        async with async_sessionmaker(engine)() as session:
            state = await session.get(CollectionState, "r-late")
            values = (
                await session.scalars(
                    select(Telemetry.value)
                    .where(Telemetry.reading_id == "r-late")
                    .order_by(Telemetry.timestamp)
                )
            ).all()
        assert values == [0.0, 1.0, 2.0]
        assert state is not None
        assert state.value == 2.0
        assert state.event_time == event + timedelta(seconds=20)
        assert state.received_at == received
    finally:
        await engine.dispose()
