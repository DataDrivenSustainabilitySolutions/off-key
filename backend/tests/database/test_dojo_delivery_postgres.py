"""Live PostgreSQL/TimescaleDB tests for PR 3 Dojo delivery-order incident replay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from off_key_core.db.migrate import apply_migrations
from off_key_core.db.models import DojoPoint, Telemetry
from off_key_core.db.system import SystemCollectionConfiguration, SystemConfiguration
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.dojo import (
    CsvImportQuery,
    DatasetFromHistory,
    RunAlignment,
    RunCreate,
    RunResultsQuery,
)
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_core.schemas.system_collection import SystemCollectionDefinition
from off_key_domain.errors import ValidationError
from off_key_domain.services.catalogue.system_collection import SystemCollectionService
from off_key_domain.services.dojo.datasets import DojoDatasets
from off_key_domain.services.dojo.runs import DojoRuns
from off_key_mqtt_radar.coverage import CoverageTracker
from off_key_mqtt_radar.dojo.replay import Replay, detection_config
from off_key_mqtt_radar.dojo.worker import (
    DojoWorker,
    WorkerOptions,
    merged_points_delivery,
)
from off_key_mqtt_radar.telemetry_log import LogClock, TelemetryLogReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from tests.support.pipelines import chained

pytestmark = pytest.mark.postgres
MEMORY_LIMIT_MB = 16384


def _async_url(url):
    return url.set(drivername="postgresql+asyncpg")


async def _seed_two_streams(session_factory):
    doc = SystemDocument(
        connections=[SystemConnection(id="push-1", label="Edge Push", protocol="push")],
        streams=[
            SystemStream(
                id="r-a",
                label="Sensor A",
                connection_id="push-1",
                topic="sensor/a",
                value_type="number",
            ),
            SystemStream(
                id="r-b",
                label="Sensor B",
                connection_id="push-1",
                topic="sensor/b",
                value_type="number",
            ),
        ],
    )
    definition = SystemCollectionService.project(
        doc, SystemCollectionDefinition(document=SystemDocument(), bindings={})
    )
    for stream in definition.document.streams:
        stream.policy = CollectionPolicy(mode="original")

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
                revision=3,
                document=definition.model_dump(mode="json"),
                updated_by="test",
            )
        )
        await session.commit()
    return {
        stream.definition.id: stream.reading_id
        for stream in definition.streams(selected_only=True)
    }


@pytest.mark.asyncio
async def test_history_import_preserves_delivery_order_and_rejects_csv_delivery_runs(
    disposable_database,
):
    """Migration 022 + import_history preserves log_seq/received_at; CSV rejects delivery mode."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)
    engine = create_async_engine(_async_url(disposable_database.url))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        reading_map = await _seed_two_streams(sessions)
        now = datetime.now(UTC).replace(microsecond=0)

        # Insert out-of-order and equal-timestamp telemetry with explicit log_seq & received_at.
        async with sessions() as session:
            session.add_all(
                [
                    Telemetry(
                        reading_id=reading_map["r-a"],
                        timestamp=now - timedelta(seconds=10),
                        received_at=now - timedelta(seconds=9),
                        value=10.0,
                        log_seq=1,
                    ),
                    Telemetry(
                        reading_id=reading_map["r-b"],
                        timestamp=now - timedelta(seconds=10),  # equal timestamp!
                        received_at=now - timedelta(seconds=8),
                        value=20.0,
                        log_seq=2,
                    ),
                    Telemetry(
                        reading_id=reading_map["r-a"],
                        timestamp=now - timedelta(seconds=15),  # out-of-order event_time!
                        received_at=now - timedelta(seconds=5),
                        value=11.0,
                        log_seq=3,
                    ),
                ]
            )
            await session.commit()

        async with sessions() as session:
            history = await DojoDatasets(session).import_history(
                DatasetFromHistory(
                    name="Incident Snapshot",
                    reading_ids=["r-a", "r-b"],
                    start=now - timedelta(minutes=5),
                    end=now + timedelta(minutes=1),
                ),
                created_by=None,
            )

        assert history.source["has_delivery_order"] is True
        assert history.source["collection_revision"] == 3

        series_by_name = {s.name: s.id for s in history.series}
        series_list = [
            {"id": series_by_name["Sensor A"], "topic": "a"},
            {"id": series_by_name["Sensor B"], "topic": "b"},
        ]

        async with sessions() as session:
            stored = (
                await session.scalars(
                    select(DojoPoint)
                    .where(DojoPoint.series_id.in_(series_by_name.values()))
                    .order_by(DojoPoint.log_seq)
                )
            ).all()
        assert [p.log_seq for p in stored] == [1, 2, 3]
        assert all(p.received_at is not None for p in stored)

        # merged_points_delivery yields strictly in log_seq order (1, 2, 3), even
        # though log_seq=3 has an earlier event_time than log_seq=1.
        delivered = [
            item async for item in merged_points_delivery(engine, series_list, batch=2)
        ]
        assert [item[4] for item in delivered] == [1, 2, 3]
        assert [item[2] for item in delivered] == [10.0, 20.0, 11.0]

        # CSV dataset has NULL log_seq -> DojoRuns.create MUST reject replay_order="delivery".
        async with sessions() as session:
            csv_ds = await DojoDatasets(session).import_csv(
                b"timestamp,x\n2026-12-13T12:00:00Z,1.0\n2026-12-13T12:00:10Z,2.0\n",
                CsvImportQuery(name="Plain CSV"),
                created_by=None,
            )
        design_1 = chained("adaptive_stream", slots=("a",))
        slot_1 = design_1.input_slots[0].id
        async with sessions() as session:
            with pytest.raises(ValidationError, match="Delivery-order replay"):
                await DojoRuns(session).create(
                    RunCreate(
                        dataset_id=csv_ds.id,
                        name="Should Fail",
                        definition=design_1,
                        bindings={slot_1: csv_ds.series[0].id},
                        alignment=RunAlignment(replay_order="delivery"),
                    ),
                    created_by=None,
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_reader_and_dojo_delivery_replay_match_on_out_of_order_incident(
    disposable_database,
):
    """Live TelemetryLogReader+MessageProcessor and Dojo delivery replay produce identical results."""
    with disposable_database.begin() as connection:
        apply_migrations(connection)
    engine = create_async_engine(_async_url(disposable_database.url))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        reading_map = await _seed_two_streams(sessions)
        base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)

        # Build 60 normal paired points + an out-of-order late spike that arrives
        # with an earlier event_time but a later log_seq and received_at.
        rows = []
        seq = 1
        for i in range(60):
            ts = base + timedelta(seconds=i)
            val_a = 10.0 + (i % 3) * 0.1
            val_b = 20.0 + (i % 2) * 0.1
            rows.append(
                Telemetry(
                    reading_id=reading_map["r-a"],
                    timestamp=ts,
                    received_at=ts,
                    value=val_a,
                    log_seq=seq,
                )
            )
            seq += 1
            rows.append(
                Telemetry(
                    reading_id=reading_map["r-b"],
                    timestamp=ts,
                    received_at=ts + timedelta(milliseconds=100),
                    value=val_b,
                    log_seq=seq,
                )
            )
            seq += 1

        # Late out-of-order reading: event_time is 5s earlier than i=59, committed after it.
        # Both live RADAR and Dojo delivery replay must drop it identically.
        late_event = base + timedelta(seconds=54, milliseconds=500)
        late_received = base + timedelta(seconds=61)
        rows.append(
            Telemetry(
                reading_id=reading_map["r-a"],
                timestamp=late_event,
                received_at=late_received,
                value=500.0,
                log_seq=seq,
            )
        )
        seq += 1
        rows.append(
            Telemetry(
                reading_id=reading_map["r-b"],
                timestamp=late_event,
                received_at=late_received + timedelta(milliseconds=50),
                value=500.0,
                log_seq=seq,
            )
        )
        seq += 1

        # Skewed-but-in-order final spike (+2s client skew relative to received_at):
        # valid under live future_tolerance_seconds=5.0, scored identically by both!
        spike_event = base + timedelta(seconds=64)
        spike_received = base + timedelta(seconds=62)
        rows.append(
            Telemetry(
                reading_id=reading_map["r-a"],
                timestamp=spike_event,
                received_at=spike_received,
                value=999.0,
                log_seq=seq,
            )
        )
        seq += 1
        rows.append(
            Telemetry(
                reading_id=reading_map["r-b"],
                timestamp=spike_event,
                received_at=spike_received + timedelta(milliseconds=50),
                value=999.0,
                log_seq=seq,
            )
        )

        async with sessions() as session:
            session.add_all(rows)
            await session.commit()

        # 1. Copy recorded history into a Dojo dataset and run DojoWorker in "delivery" mode.
        async with sessions() as session:
            dataset = await DojoDatasets(session).import_history(
                DatasetFromHistory(
                    name="Out-of-Order Incident",
                    reading_ids=["r-a", "r-b"],
                    start=base - timedelta(seconds=10),
                    end=base + timedelta(minutes=5),
                ),
                created_by=None,
            )

        design = chained("adaptive_stream", slots=("a", "b"))
        series_by_name = {s.name: s.id for s in dataset.series}
        bindings = {
            design.input_slots[0].id: series_by_name["Sensor A"],
            design.input_slots[1].id: series_by_name["Sensor B"],
        }
        async with sessions() as session:
            run_view = await DojoRuns(session).create(
                RunCreate(
                    dataset_id=dataset.id,
                    name="Delivery Parity Run",
                    definition=design,
                    bindings=bindings,
                    alignment=RunAlignment(replay_order="delivery"),
                ),
                created_by=None,
            )

        worker = DojoWorker(
            engine,
            WorkerOptions(worker_id="w-delivery", memory_limit_mb=MEMORY_LIMIT_MB),
        )
        assert await worker.run_once() is True

        async with sessions() as session:
            finished = await DojoRuns(session).get(run_view.id)
            dojo_page = await DojoRuns(session).results(
                run_view.id, RunResultsQuery(limit=500)
            )
        assert finished.status == "succeeded", finished.error
        dojo_results = [
            (r.sequence, r.timestamp, r.phase, r.score, r.threshold, r.alarm)
            for r in dojo_page.items
        ]
        assert len(dojo_results) > 0
        # The late out-of-order reading must NOT have been reordered into history,
        # and the skewed final spike must be scored at the end.
        assert all(row[1] != late_event for row in dojo_results)
        assert dojo_results[-1][1] == spike_event

        # 2. Replay the exact same rows directly from live TelemetryLogReader into
        # an identical Replay processor, verifying exact parity with live delivery.
        live_readings = []
        reader = TelemetryLogReader(
            sessions,
            [reading_map["r-a"], reading_map["r-b"]],
            clock=LogClock(),
            coverage=CoverageTracker(),
        )
        await reader.place(0)

        async def _collect(reading):
            live_readings.append(reading)
            reader.record_processed(reading.log_seq, reading.received_at)

        reader.set_handler(_collect)
        while True:
            fetched = await reader._read()
            if not fetched:
                break
            for item in fetched:
                await reader._hand_over(item, sample=True)
        assert [r.log_seq for r in live_readings] == list(range(1, seq + 1))

        # Map live reading_ids to the Dojo series IDs to run through identical Replay.
        reverse_map = {
            reading_map["r-a"]: series_by_name["Sensor A"],
            reading_map["r-b"]: series_by_name["Sensor B"],
        }
        from off_key_core.schemas.pipelines import PipelineExecutionConfig

        async with sessions() as session:
            from off_key_core.db.models import DojoRun

            run_row = await session.get(DojoRun, run_view.id)
            assert run_row is not None
            exec_cfg = PipelineExecutionConfig.model_validate(
                run_row.config["execution"]
            )
            align_cfg = RunAlignment.model_validate(run_row.config["alignment"])

        live_replay = Replay(detection_config(exec_cfg, align_cfg, MEMORY_LIMIT_MB))
        try:
            live_results = []
            for reading in live_readings:
                res = live_replay.step(
                    reverse_map[reading.reading_id],
                    reading.effective_event_at.timestamp(),
                    float(reading.value),
                    received_at=reading.received_at.timestamp(),
                    log_seq=reading.log_seq,
                )
                if res is not None:
                    live_results.append(
                        (
                            res.sequence,
                            res.timestamp,
                            res.phase,
                            res.score,
                            res.threshold,
                            res.alarm,
                        )
                    )
        finally:
            live_replay.close()

        assert dojo_results == live_results
    finally:
        await engine.dispose()
