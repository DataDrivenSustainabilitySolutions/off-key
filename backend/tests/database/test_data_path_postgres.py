"""Data-path integrity against live PostgreSQL/TimescaleDB."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from off_key_core.db.ingest import IngestToken
from off_key_core.db.migrate import apply_migrations
from off_key_core.db.models import CollectionState, Telemetry
from off_key_core.db.system import SystemCollectionConfiguration, SystemConfiguration
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_core.schemas.system_collection import SystemCollectionDefinition
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.errors import ConflictError
from off_key_domain.services.catalogue.system_collection import SystemCollectionService
from off_key_domain.services.collection.push_ingest import PushIngestService
from off_key_domain.services.collection.push_samples import PushSample
from off_key_mqtt_radar.coverage import CoverageTracker
from off_key_mqtt_radar.telemetry_log import LogClock, TelemetryLogReader
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.push import pushed

pytestmark = pytest.mark.postgres


def _async_url(url):
    return url.set(drivername="postgresql+asyncpg")


async def _seed_push_source(session_factory) -> IngestToken:
    doc = SystemDocument(
        connections=[SystemConnection(id="push-1", label="Edge Push", protocol="push")],
        streams=[
            SystemStream(
                id="r-temp",
                label="Temperature",
                connection_id="push-1",
                topic="sensor/temp",
                value_type="number",
            )
        ],
    )
    definition = SystemCollectionService.project(
        doc, SystemCollectionDefinition(document=SystemDocument(), bindings={})
    )
    definition.document.streams[0].policy = CollectionPolicy(mode="original")

    token = IngestToken(
        id="tok-pr1",
        connection_id="push-1",
        name="PR1 token",
        token_hash="hash-pr1",
        token_hint="pr10",
    )
    async with session_factory() as session:
        session.add(
            SystemConfiguration(
                id=1,
                revision=1,
                document=doc.model_dump(mode="json"),
                updated_by="test",
            )
        )
        session.add(
            SystemCollectionConfiguration(
                id=1,
                revision=1,
                document=definition.model_dump(mode="json"),
                updated_by="test",
            )
        )
        session.add(token)
        await session.commit()
    return token


@pytest.mark.asyncio
async def test_repeats_are_counted_and_shared_timestamps_keep_every_value(
    disposable_database,
):
    """A repeat stores nothing; a different value on one timestamp is kept after it."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)

    engine = create_async_engine(_async_url(disposable_database.url))
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        token = await _seed_push_source(session_factory)
        ts1 = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
        ts2 = ts1 + timedelta(seconds=10)

        async def push(*samples):
            async with session_factory() as session:
                service = PushIngestService(session, settings=SystemLiveSettings())
                return await service.ingest_batch(
                    token,
                    [
                        PushSample("r-temp", None, value, True, ts.isoformat())
                        for value, ts in samples
                    ],
                )

        async def stored():
            async with session_factory() as session:
                rows = (
                    await session.execute(
                        select(Telemetry.timestamp, Telemetry.value)
                        .where(Telemetry.reading_id == "r-temp")
                        .order_by(Telemetry.log_seq)
                    )
                ).all()
                state = await session.get(CollectionState, "r-temp")
                assert state is not None
                return [tuple(row) for row in rows], (state.value, state.event_time)

        first = await push((21.0, ts1))
        assert (first.accepted, first.deduplicated) == (1, 0)

        repeat = await push((21.0, ts1))
        assert (repeat.accepted, repeat.deduplicated) == (0, 1)
        assert await stored() == ([(ts1, 21.0)], (21.0, ts1))

        # A device stamping whole seconds sends three values for one second.
        burst = await push((30.0, ts2), (88.0, ts2), (30.0, ts2))
        assert (burst.accepted, burst.deduplicated) == (2, 1)
        after = ts2 + timedelta(microseconds=1)
        assert await stored() == (
            [(ts1, 21.0), (ts2, 30.0), (after, 88.0)],
            (88.0, after),
        )

        # Redelivering the burst finds every value already stored.
        redelivered = await push((30.0, ts2), (88.0, ts2))
        assert (redelivered.accepted, redelivered.deduplicated) == (0, 2)

        # A late different value for an older second never regresses state.
        late = await push((99.0, ts1))
        assert (late.accepted, late.deduplicated) == (1, 0)
        rows, state = await stored()
        assert rows[-1] == (ts1 + timedelta(microseconds=1), 99.0)
        assert state == (88.0, after)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_push_larger_than_one_statement_stores_every_sample(
    disposable_database,
):
    """6,000 rows bind 36,000 parameters, past the 32,767 one statement may carry."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)

    engine = create_async_engine(_async_url(disposable_database.url))
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        token = await _seed_push_source(session_factory)
        start = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=30)
        samples = [
            PushSample(
                "r-temp",
                None,
                float(index),
                True,
                (start + timedelta(milliseconds=index)).isoformat(),
            )
            for index in range(6_000)
        ]
        async with session_factory() as session:
            service = PushIngestService(
                session, settings=SystemLiveSettings(PUSH_INGEST_MAX_BATCH_SIZE=6_000)
            )
            result = await service.ingest_batch(token, samples)
        assert (result.accepted, result.deduplicated) == (6_000, 0)

        async with session_factory() as session:
            stored = await session.scalar(
                select(func.count()).where(Telemetry.reading_id == "r-temp")
            )
        assert stored == 6_000
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_same_idempotency_key_serializes_cleanly(disposable_database):
    """Concurrent requests with one Idempotency-Key commit once and replay cleanly."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)

    engine = create_async_engine(_async_url(disposable_database.url))
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        token = await _seed_push_source(session_factory)
        ts = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=5)
        batch = [{"reading_id": "r-temp", "value": 42.0, "timestamp": ts.isoformat()}]

        async def _submit():
            async with session_factory() as session:
                service = PushIngestService(session, settings=SystemLiveSettings())
                return await service.ingest_batch(
                    token, pushed(batch), idempotency_key="retry-key-1"
                )

        res_a, res_b = await asyncio.gather(_submit(), _submit())
        assert sorted([res_a.idempotency_replayed, res_b.idempotency_replayed]) == [
            False,
            True,
        ]
        assert res_a.accepted == 1
        assert res_b.accepted == 1

        async with session_factory() as session:
            rows = (
                await session.scalars(
                    select(Telemetry).where(Telemetry.reading_id == "r-temp")
                )
            ).all()
            assert len(rows) == 1

        # Same key with different payload raises ConflictError (409).
        async with session_factory() as session:
            service = PushIngestService(session, settings=SystemLiveSettings())
            with pytest.raises(ConflictError):
                await service.ingest_batch(
                    token,
                    pushed(
                        [
                            {
                                "reading_id": "r-temp",
                                "value": 99.0,
                                "timestamp": ts.isoformat(),
                            }
                        ]
                    ),
                    idempotency_key="retry-key-1",
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_push_time_bounds_and_radar_reader_never_silently_skip_rows(
    disposable_database,
):
    """Outliers fail at intake; accepted skewed and late rows still reach RADAR."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)

    engine = create_async_engine(_async_url(disposable_database.url))
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        token = await _seed_push_source(session_factory)

        reader = TelemetryLogReader(
            session_factory,
            ["r-temp"],
            clock=LogClock(),
            coverage=CoverageTracker(),
            poll_seconds=0.05,
        )
        await reader.place(0)
        seen: list[float] = []

        async def _handle(reading):
            seen.append(float(reading.value))
            reader.record_processed(reading.log_seq, reading.received_at)

        reader.set_handler(_handle)

        now = datetime.now(UTC).replace(microsecond=0)

        # 1. +24h future and -2h old samples are rejected at intake before commit.
        async with session_factory() as session:
            service = PushIngestService(session, settings=SystemLiveSettings())
            rej = await service.ingest_batch(
                token,
                pushed(
                    [
                        {
                            "reading_id": "r-temp",
                            "value": 999.0,
                            "timestamp": (now + timedelta(hours=24)).isoformat(),
                        },
                        {
                            "reading_id": "r-temp",
                            "value": -999.0,
                            "timestamp": (now - timedelta(hours=2)).isoformat(),
                        },
                    ]
                ),
            )
        assert rej.accepted == 0
        assert rej.rejected == 2
        assert {err.reason for err in rej.errors} == {
            "timestamp_in_future",
            "timestamp_too_old",
        }

        # 2. +4m skewed sample (within 5m tolerance) is accepted and delivered,
        # and does NOT blind subsequent current samples.
        async with session_factory() as session:
            service = PushIngestService(session, settings=SystemLiveSettings())
            ok1 = await service.ingest_batch(
                token,
                pushed(
                    [
                        {
                            "reading_id": "r-temp",
                            "value": 100.0,
                            "timestamp": (now + timedelta(minutes=4)).isoformat(),
                        }
                    ]
                ),
            )
        assert ok1.accepted == 1

        rows = await reader._read()
        for r in rows:
            await reader._hand_over(r, sample=True)
        assert seen == [100.0]
        assert reader.watermark_timestamp is not None
        assert reader.watermark_timestamp < now + timedelta(minutes=1)

        # 3. Three current samples + one -55m late sample (within 1h past bound)
        # all arrive and are delivered without silent skipping.
        async with session_factory() as session:
            service = PushIngestService(session, settings=SystemLiveSettings())
            ok2 = await service.ingest_batch(
                token,
                pushed(
                    [
                        {
                            "reading_id": "r-temp",
                            "value": 1.0,
                            "timestamp": (now - timedelta(seconds=3)).isoformat(),
                        },
                        {
                            "reading_id": "r-temp",
                            "value": 2.0,
                            "timestamp": (now - timedelta(seconds=2)).isoformat(),
                        },
                        {
                            "reading_id": "r-temp",
                            "value": 3.0,
                            "timestamp": (now - timedelta(seconds=1)).isoformat(),
                        },
                        {
                            "reading_id": "r-temp",
                            "value": 55.0,
                            "timestamp": (now - timedelta(minutes=55)).isoformat(),
                        },
                    ]
                ),
            )
        assert ok2.accepted == 4

        rows2 = await reader._read()
        for r in rows2:
            await reader._hand_over(r, sample=True)
        assert seen == [100.0, 1.0, 2.0, 3.0, 55.0]
    finally:
        await engine.dispose()
