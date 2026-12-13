"""Real external MQTT -> direct SystemCollector -> TimescaleDB integration."""

import asyncio
import json
from contextlib import asynccontextmanager
from functools import partial

import pytest
import pytest_asyncio
from off_key_core.db.collection_runtime import read_collection_runtime
from off_key_core.db.locks import SYSTEM_INGRESS_LOCK
from off_key_core.db.models import CollectionState, Telemetry
from off_key_core.db.worker_ownership import WorkerOwnership, WorkerOwnershipLost
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.collection_rules import (
    CollectionRuleEdit,
    CollectionRuleScope,
    SystemCollectionRuleChange,
)
from off_key_core.schemas.system import SystemChange, SystemDocument, SystemSnapshot
from off_key_core.schemas.system_collection import SystemCollectionChange
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.services.catalogue import (
    system_collection as collection_module,
)
from off_key_domain.services.catalogue.system import SystemService
from off_key_domain.services.catalogue.system_live import SystemLiveService
from off_key_domain.services.collection import collector as collector_module
from off_key_domain.services.collection.collector import SystemCollector
from paho.mqtt.publish import multiple, single
from sqlalchemy import func, select

from . import environment as fixture

pytestmark = fixture.pytestmark
until = fixture.until


@pytest.mark.asyncio
async def test_live_scope_switches_topics_on_two_brokers():
    settings = SystemLiveSettings(
        SYSTEM_LIVE_ENABLED=True, SYSTEM_LIVE_ALLOWED_HOSTS=["127.0.0.1"]
    )
    viewer = SystemLiveService(settings)
    ports = {"line-a": 28884, "line-b": 28885}
    document = SystemDocument.model_validate(
        {
            "connections": [
                {"id": key, "label": key, "host": "127.0.0.1", "port": port}
                for key, port in ports.items()
            ],
            "streams": [
                {
                    "id": f"{key}-{scope}",
                    "label": scope,
                    "connection_id": key,
                    "topic": f"live-scope/{scope}",
                }
                for key in ports
                for scope in ("original", "updated")
            ],
        }
    )
    snapshot = SystemSnapshot(revision=1, document=document, storage_origin="saved")

    async def connected():
        states = viewer.snapshot(0)["connections"]
        return len(states) == len(ports) and all(
            item["state"] == "connected" for item in states
        )

    try:
        lease = await viewer.acquire(
            snapshot, 1, 1, [f"{key}-original" for key in ports]
        )
        await until(connected)
        workers = viewer.connection_workers.copy()
        selected = [f"{key}-updated" for key in ports]
        await viewer.renew(snapshot, 1, lease["lease_id"], selected)
        assert viewer.connection_workers == workers
        await until(connected)

        async def observed():
            samples = viewer.snapshot(0)["samples"]
            if {item["stream_id"] for item in samples} == set(selected):
                return True
            await asyncio.gather(
                *(
                    asyncio.to_thread(
                        single,
                        "live-scope/updated",
                        "42",
                        hostname="127.0.0.1",
                        port=port,
                    )
                    for port in ports.values()
                )
            )
            return False

        await until(observed)
    finally:
        await viewer.stop()


@pytest_asyncio.fixture
async def database_session(monkeypatch):
    async with asynccontextmanager(fixture.database.__wrapped__)(monkeypatch) as value:
        yield value


async def collection_applied(sessions, collector: SystemCollector, *, idle=False):
    async with sessions() as session:
        runtime = await read_collection_runtime(session)
        return (
            runtime.collection.get("revision") == runtime.revision
            and runtime.collection.get("status") == "applied"
            and runtime.ingress.get("revision") == runtime.revision
            and runtime.ingress.get("status") == "applied"
            and (not collector.workers if idle else bool(collector.workers))
            and all(
                state["state"] == "connected" for state in collector.states.values()
            )
        )


@pytest.mark.asyncio
async def test_generic_collection_is_independent_of_view_leases_and_stops_on_off(
    monkeypatch, database_session
):
    engine, sessions = database_session
    settings = SystemLiveSettings(
        SYSTEM_LIVE_ENABLED=True,
        SYSTEM_LIVE_ALLOWED_HOSTS=["127.0.0.1"],
        COLLECTION_FLUSH_INTERVAL_SECONDS=0.1,
    )
    monkeypatch.setattr(collector_module, "get_async_engine", lambda: engine)
    monkeypatch.setattr(collector_module, "get_async_session_local", lambda: sessions)
    monkeypatch.setattr(collection_module, "get_system_live_settings", lambda: settings)
    doc = SystemDocument.model_validate(
        {
            "connections": [
                {
                    "id": "factory",
                    "label": "Factory",
                    "host": "127.0.0.1",
                    "port": 28884,
                }
            ],
            "devices": [
                {"id": "machine", "label": "Machine", "connection_id": "factory"}
            ],
            "streams": [
                {
                    "id": "temperature",
                    "label": "Temperature",
                    "connection_id": "factory",
                    "device_id": "machine",
                    "topic": "factory/machine/readings",
                    "payload_pointer": "/temperature",
                },
                {
                    "id": "humidity",
                    "label": "Humidity",
                    "connection_id": "factory",
                    "device_id": "machine",
                    "topic": "factory/machine/readings",
                    "payload_pointer": "/humidity",
                },
                {
                    "id": "running",
                    "label": "Running",
                    "connection_id": "factory",
                    "device_id": "machine",
                    "topic": "factory/machine/readings",
                    "payload_pointer": "/running",
                    "value_type": "boolean",
                },
            ],
        }
    )
    async with sessions.begin() as session:
        saved = await SystemService(session).save(
            SystemChange(expected_revision=0, document=doc),
            actor="integration@example.com",
        )
    collector = SystemCollector(settings=settings, session_factory=sessions)
    viewer = SystemLiveService(settings)

    async def rows():
        async with sessions() as session:
            return await session.scalar(select(func.count()).select_from(Telemetry))

    recorded = partial(recorded_log, sessions)

    async def publish(value):
        await asyncio.to_thread(
            single,
            "factory/machine/readings",
            readings(value),
            hostname="127.0.0.1",
            port=28884,
        )

    async def policy(ids, mode, interval=1):
        async with sessions.begin() as session:
            snapshot = await SystemService(session).read()
            return await SystemService(session).apply_collection(
                SystemCollectionChange(
                    expected_revision=snapshot.revision,
                    expected_collection_revision=snapshot.runtime.collection_revision,
                    stream_ids=ids,
                    policy=CollectionPolicy(mode=mode, interval_seconds=interval),
                ),
                actor="integration@example.com",
            )

    try:
        # A temporary live view receives data without creating recorded telemetry.
        lease = await viewer.acquire(saved, 1, saved.revision, ["temperature"])
        await asyncio.sleep(0.3)
        for value in range(3):
            await publish(20 + value)
            await asyncio.sleep(0.2)
        assert await rows() == 0
        assert viewer.snapshot(0)["samples"]
        await viewer.release(1, lease["lease_id"])
        assert not viewer.workers
        async with sessions.begin() as session:
            snapshot = await SystemService(session).read()
            await SystemService(session).apply_collection(
                SystemCollectionRuleChange(
                    expected_revision=snapshot.revision,
                    expected_collection_revision=snapshot.runtime.collection_revision,
                    rule_changes=[
                        CollectionRuleEdit(
                            scope=CollectionRuleScope(
                                kind="topic",
                                connection_id="factory",
                                topic_prefix="factory/machine",
                            ),
                            policy=CollectionPolicy(mode="sample", interval_seconds=1),
                        ),
                        CollectionRuleEdit(
                            scope=CollectionRuleScope(
                                kind="reading",
                                connection_id="factory",
                                reading_id="humidity",
                            ),
                            policy=CollectionPolicy(mode="off"),
                        ),
                    ],
                ),
                actor="integration@example.com",
            )
        await collector.start()
        await until(lambda: collection_applied(sessions, collector))
        for value in range(5):
            await publish(25 + value)
            await asyncio.sleep(0.25)
        await until(lambda: temperature_recorded(recorded))
        stored = await recorded()
        # The boolean reading is stored too, in its own column.
        assert {reading for reading, _ in stored} <= {"temperature", "running"}
        temperatures = [value for reading, value in stored if reading == "temperature"]
        assert all(isinstance(value, float) for value in temperatures)
        assert len(temperatures) <= 3
        async with sessions() as session:
            states = list(await session.scalars(select(CollectionState)))
            assert any(state.value is True for state in states)
        # A future catalogue field stays Off until this parent explicitly admits it.
        async with sessions.begin() as session:
            snapshot = await SystemService(session).read()
            addition = snapshot.document.model_copy(deep=True)
            addition.streams.append(
                addition.streams[0].model_copy(
                    update={
                        "id": "voltage",
                        "label": "Voltage",
                        "payload_pointer": "/voltage",
                    }
                )
            )
            snapshot = await SystemService(session).save(
                SystemChange(expected_revision=snapshot.revision, document=addition),
                actor="integration@example.com",
            )
            assert snapshot.runtime.bindings["voltage"]["policy"]["mode"] == "off"
            assert snapshot.runtime.bindings["voltage"]["policy_origin"]["needs_review"]
        await until(lambda: collection_applied(sessions, collector))
        await publish(31)
        await asyncio.sleep(1.2)
        assert all(reading != "voltage" for reading, _ in await recorded())
        async with sessions.begin() as session:
            snapshot = await SystemService(session).read()
            await SystemService(session).apply_collection(
                SystemCollectionRuleChange(
                    expected_revision=snapshot.revision,
                    expected_collection_revision=snapshot.runtime.collection_revision,
                    rule_changes=[
                        CollectionRuleEdit(
                            scope=CollectionRuleScope(
                                kind="topic",
                                connection_id="factory",
                                topic_prefix="factory/machine",
                            ),
                            policy=CollectionPolicy(mode="sample", interval_seconds=1),
                            include_future_readings=True,
                        )
                    ],
                ),
                actor="integration@example.com",
            )
        await until(lambda: collection_applied(sessions, collector))
        await publish(32)

        await until(lambda: voltage_recorded(sessions, recorded))
        await policy(["voltage"], "off")
        await until(lambda: collection_applied(sessions, collector))
        # Browser is closed; the selected collector remains active.
        before = await rows()
        for value in range(5):
            await publish(35 + value)
            await asyncio.sleep(0.3)
        assert await rows() > before
        await policy(["temperature"], "original")
        await until(lambda: collection_applied(sessions, collector))
        before = await rows()
        # One persistent connection sends fresh observations as fast as QoS 1
        # acknowledgements allow, without artificial spacing that hides bursts.
        await publish_sequence(range(45, 53))
        await until(lambda: reached_rows(rows, before + 8))
        assert await rows() == before + 8
        saved = await policy(["temperature", "running"], "off")

        await until(lambda: collection_applied(sessions, collector, idle=True))
        before = await rows()
        for _ in range(4):
            await publish(99)
            await asyncio.sleep(0.3)
        assert await rows() == before
        # Unselected fields sharing the same topic never become detector inputs.
        assert {reading for reading, _ in await recorded()} <= {
            "temperature",
            "running",
            "voltage",
        }
    finally:
        await viewer.close()
        await collector.stop()


@pytest.mark.asyncio
async def test_live_timescaledb_ownership_fencing_and_idempotent_dedup(
    database_session,
):
    """Real PostgreSQL fencing blocks stale writers; duplicates dedup cleanly."""
    from datetime import UTC, datetime

    from off_key_domain.services.collection.models import (
        CollectionStateUpdate,
        CollectionWriteItem,
        TelemetryRecord,
    )
    from off_key_domain.services.collection.writer import TelemetryWriter

    engine, sessions = database_session
    ts = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    item = CollectionWriteItem(
        telemetry=TelemetryRecord(
            reading_id="fence-reading", timestamp=ts, value=42.5, created=ts
        ),
        state=CollectionStateUpdate(
            reading_id="fence-reading", value=42.5, received_at=ts, is_snapshot=False
        ),
    )

    async with engine.connect() as conn_a, engine.connect() as conn_b:
        lease_a = await WorkerOwnership.acquire(conn_a, SYSTEM_INGRESS_LOCK)
        assert lease_a is not None
        assert await WorkerOwnership.acquire(conn_b, SYSTEM_INGRESS_LOCK) is None

        writer = TelemetryWriter(sessions, batch_size=10, batch_timeout=0.05)
        writer.ownership = lease_a
        await writer.start()
        try:
            # Duplicate writes of the same (reading_id, timestamp) commit once.
            await writer.write_items([item, item])
            await writer.drain()
        finally:
            await writer.stop(drain=True)

        async with sessions() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(Telemetry)
                .where(Telemetry.reading_id == "fence-reading")
            )
            state = await session.get(CollectionState, "fence-reading")
            assert count == 1
            assert state is not None and state.value == 42.5

        # Release lease_a and let conn_b take over; stale writer MUST fail.
        await lease_a.release(conn_a)
        lease_b = await WorkerOwnership.acquire(conn_b, SYSTEM_INGRESS_LOCK)
        assert lease_b is not None

        stale_writer = TelemetryWriter(sessions, batch_size=1, batch_timeout=0.05)
        stale_writer.ownership = lease_a
        ts2 = datetime(2026, 6, 1, 12, 0, 5, tzinfo=UTC)
        stale_item = CollectionWriteItem(
            telemetry=TelemetryRecord(
                reading_id="fence-reading", timestamp=ts2, value=99.0, created=ts2
            ),
            state=CollectionStateUpdate(
                reading_id="fence-reading",
                value=99.0,
                received_at=ts2,
                is_snapshot=False,
            ),
        )
        await stale_writer.start()
        try:
            await stale_writer.write_item(stale_item)
            with pytest.raises(WorkerOwnershipLost):
                await stale_writer.drain()
        finally:
            await stale_writer.stop(drain=False)
            await lease_b.release(conn_b)

        # Neither telemetry nor collection_state changed from the fenced write!
        async with sessions() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(Telemetry)
                .where(Telemetry.reading_id == "fence-reading")
            )
            state = await session.get(CollectionState, "fence-reading")
            assert count == 1
            assert state is not None and state.value == 42.5


async def recorded_log(sessions):
    """Detectors read the stored telemetry log, so it is their view of the data."""
    async with sessions() as session:
        result = await session.execute(
            select(Telemetry.reading_id, Telemetry.value).order_by(Telemetry.log_seq)
        )
        return [tuple(row) for row in result]


async def voltage_recorded(sessions, recorded):
    async with sessions() as session:
        state = await session.get(CollectionState, "voltage")
        return (
            state is not None
            and state.value == 230
            and any(reading == "voltage" for reading, _ in await recorded())
        )


async def temperature_recorded(recorded):
    return any(reading == "temperature" for reading, _ in await recorded())


async def reached_rows(rows, expected):
    return await rows() >= expected


def readings(value):
    return json.dumps(
        {"temperature": value, "humidity": 50, "running": True, "voltage": 230}
    )


async def publish_sequence(values):
    # Paho advances this sequence on PUBACK and returns after every QoS 1
    # message is acknowledged, preserving upstream ordering on one socket.
    await asyncio.to_thread(
        multiple,
        [
            {"topic": "factory/machine/readings", "payload": readings(value), "qos": 1}
            for value in values
        ],
        hostname="127.0.0.1",
        port=28884,
    )
