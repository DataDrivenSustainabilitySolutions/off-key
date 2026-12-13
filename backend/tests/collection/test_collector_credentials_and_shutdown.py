"""Live collector credential refresh and graceful shutdown drain."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock

import pytest
from off_key_core.db.worker_ownership import WorkerOwnershipLost
from off_key_core.schemas.system import SystemDocument
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)
from off_key_domain.config.system_live import LiveCredential, SystemLiveSettings
from off_key_domain.services.collection import collector as collector_module
from off_key_domain.services.collection.collector import SystemCollector
from pydantic import SecretStr


def _fake_execute_result(stmt):
    rows: list[tuple] = []
    if "INSERT INTO telemetry" in str(stmt):
        multi = getattr(stmt, "_multi_values", None) or ()
        for batch in multi:
            for row in batch:
                by_name = {getattr(k, "key", k): v for k, v in row.items()}
                rows.append((by_name["reading_id"], by_name["timestamp"]))
    return SimpleNamespace(rowcount=len(rows) or 1, all=lambda: rows)


class _FakeWorker:
    instances: ClassVar[list[_FakeWorker]] = []

    def __init__(
        self,
        connection,
        topics,
        credential,
        on_message,
        on_state,
        proxy=None,
        session_id=None,
        on_gap=None,
        guarded=False,
    ):
        self.session_id = session_id
        self.on_gap = on_gap
        self.guarded = guarded
        self.connection = connection
        self.topics = topics
        self.credential = credential
        self.on_message = on_message
        self.on_state = on_state
        self.started = False
        self.stopped = False
        _FakeWorker.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def _two_broker_catalog() -> SystemCollectionDefinition:
    document = SystemDocument.model_validate(
        {
            "connections": [
                {
                    "id": "b1",
                    "label": "Broker 1",
                    "host": "b1.example",
                    "credential_ref": "cred-1",
                },
                {
                    "id": "b2",
                    "label": "Broker 2",
                    "host": "b2.example",
                    "credential_ref": "cred-2",
                },
            ],
            "devices": [
                {"id": "d1", "label": "D1", "connection_id": "b1"},
                {"id": "d2", "label": "D2", "connection_id": "b2"},
            ],
            "streams": [
                {
                    "id": "s1",
                    "label": "S1",
                    "connection_id": "b1",
                    "device_id": "d1",
                    "topic": "t/1",
                    "value_type": "number",
                    "policy": {"mode": "original", "interval_seconds": 10},
                },
                {
                    "id": "s2",
                    "label": "S2",
                    "connection_id": "b2",
                    "device_id": "d2",
                    "topic": "t/2",
                    "value_type": "number",
                    "policy": {"mode": "original", "interval_seconds": 10},
                },
            ],
        }
    )
    return SystemCollectionDefinition(
        document=document, bindings=build_bindings(document), generation="gen-creds"
    )


@pytest.mark.asyncio
async def test_collector_refreshes_changed_credential_without_restarting_unaffected(
    monkeypatch,
):
    """Updating cred-1 restarts only b1 with new password; KEK re-wrap skips restart."""
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)

    # Start with cred-1 missing (b1 blocked) and cred-2 present (b2 connected).
    db_store: dict[tuple[str, str], tuple[LiveCredential, datetime]] = {
        ("mqtt", "cred-2"): (
            LiveCredential(username="u2", password=SecretStr("p2")),
            datetime(2026, 12, 13, 10, 0, 0, tzinfo=UTC),
        ),
    }

    async def fake_load_versions(session, refs):
        return {k: db_store[k][1] for k in refs if k in db_store}

    async def fake_load_creds(session, *, refs=None, settings=None):
        keys = refs if refs is not None else db_store.keys()
        return {k: db_store[k][0] for k in keys if k in db_store}

    monkeypatch.setattr(
        collector_module, "_load_credential_versions", fake_load_versions
    )
    monkeypatch.setattr(collector_module, "load_db_credentials", fake_load_creds)

    class _Session:
        async def scalar(self, stmt):
            return "test-installation"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, stmt, params=None):
            return _fake_execute_result(stmt)

        async def commit(self):
            pass

    settings = SystemLiveSettings(
        SYSTEM_LIVE_ALLOWED_HOSTS=["b1.example", "b2.example"]
    )
    collector = SystemCollector(settings=settings, session_factory=lambda: _Session())
    await collector.writer.start()
    try:
        cat = _two_broker_catalog()
        row = SimpleNamespace(revision=1, document=cat.model_dump(mode="json"))
        await collector._reconcile_row(row)

        assert collector.states["b1"]["state"] == "blocked"
        assert len(_FakeWorker.instances) == 1
        b2_worker = _FakeWorker.instances[0]
        assert b2_worker.connection.id == "b2"

        # 1. Creating previously missing cred-1 unblocks b1 without restarting b2.
        db_store[("mqtt", "cred-1")] = (
            LiveCredential(username="u1", password=SecretStr("p1-v1")),
            datetime(2026, 12, 13, 10, 1, 0, tzinfo=UTC),
        )
        reconnected = await collector._refresh_credentials_locked()
        assert reconnected == ["b1"]
        assert len(_FakeWorker.instances) == 2
        b1_v1 = _FakeWorker.instances[1]
        assert b1_v1.credential.password.get_secret_value() == "p1-v1"
        assert b2_worker.stopped is False

        # 2. Updating cred-1 password restarts only b1 with p1-v2.
        db_store[("mqtt", "cred-1")] = (
            LiveCredential(username="u1", password=SecretStr("p1-v2")),
            datetime(2026, 12, 13, 10, 2, 0, tzinfo=UTC),
        )
        reconnected = await collector._refresh_credentials_locked()
        assert reconnected == ["b1"]
        assert b1_v1.stopped is True
        assert b2_worker.stopped is False
        b1_v2 = _FakeWorker.instances[2]
        assert b1_v2.credential.password.get_secret_value() == "p1-v2"

        # 3. Pure KEK rotation bumps updated_at with same plaintext -> zero restarts.
        db_store[("mqtt", "cred-1")] = (
            LiveCredential(username="u1", password=SecretStr("p1-v2")),
            datetime(2026, 12, 13, 10, 3, 0, tzinfo=UTC),
        )
        reconnected = await collector._refresh_credentials_locked()
        assert reconnected == []
        assert b1_v2.stopped is False
        assert b2_worker.stopped is False
    finally:
        await collector.writer.stop(drain=False)


@pytest.mark.asyncio
async def test_recording_edit_restarts_only_the_source_it_changes(monkeypatch):
    """Editing b1's reading leaves b2's client, queue and latest state alone."""
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)

    async def fake_load_creds(session, *, refs=None, settings=None):
        return {
            ref: LiveCredential(username="u", password=SecretStr("p"))
            for ref in refs or ()
        }

    async def fake_load_versions(session, refs):
        return {}

    monkeypatch.setattr(collector_module, "load_db_credentials", fake_load_creds)
    monkeypatch.setattr(
        collector_module, "_load_credential_versions", fake_load_versions
    )
    state_deletes: list[str] = []

    class _Session:
        async def scalar(self, stmt):
            return "test-installation"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, stmt, params=None):
            if "DELETE FROM collection_state" in str(stmt):
                state_deletes.append(
                    str(stmt.compile(compile_kwargs={"literal_binds": True}))
                )
            return _fake_execute_result(stmt)

        async def commit(self):
            pass

    collector = SystemCollector(
        settings=SystemLiveSettings(
            SYSTEM_LIVE_ALLOWED_HOSTS=["b1.example", "b2.example"]
        ),
        session_factory=lambda: _Session(),
    )
    await collector.writer.start()
    try:
        first = _two_broker_catalog()
        await collector._reconcile_row(
            SimpleNamespace(revision=1, document=first.model_dump(mode="json"))
        )
        b1, b2 = (
            next(w for w in _FakeWorker.instances if w.connection.id == source)
            for source in ("b1", "b2")
        )
        b2.on_message("t/2", b"7.5", False)
        assert collector.buffer.metrics()["original_queue"] == 1
        state_deletes.clear()

        second = first.model_copy(deep=True)
        stream = next(s for s in second.document.streams if s.connection_id == "b1")
        stream.payload_pointer = "/value"
        second.generation = "gen-2"
        await collector._reconcile_row(
            SimpleNamespace(revision=2, document=second.model_dump(mode="json"))
        )

        assert b1.stopped is True
        assert b2.stopped is False
        assert collector.source_workers["b2"] is b2
        replacement = collector.source_workers["b1"]
        assert replacement is not b1 and replacement.connection.id == "b1"
        # b2's queued observation survived and its messages still count.
        assert collector.buffer.metrics()["original_queue"] == 1
        b2.on_message("t/2", b"8.5", False)
        assert collector.buffer.metrics()["original_queue"] == 2
        # Only b1's reading loses its latest state.
        assert len(state_deletes) == 1
        assert stream.id not in state_deletes[0]
        b2_reading = next(
            s.id for s in second.document.streams if s.connection_id == "b2"
        )
        assert b2_reading in state_deletes[0]
    finally:
        await collector.writer.stop(drain=False)


def _single_broker_catalog(generation: str) -> SystemCollectionDefinition:
    doc = SystemDocument.model_validate(
        {
            "connections": [{"id": "b1", "label": "B1", "host": "b1.example"}],
            "devices": [{"id": "d1", "label": "D1", "connection_id": "b1"}],
            "streams": [
                {
                    "id": "s1",
                    "label": "S1",
                    "connection_id": "b1",
                    "device_id": "d1",
                    "topic": "t/1",
                    "value_type": "number",
                    "policy": {"mode": "original", "interval_seconds": 10},
                }
            ],
        }
    )
    return SystemCollectionDefinition(
        document=doc, bindings=build_bindings(doc), generation=generation
    )


class _FakeOwnershipConn:
    async def execute(self, stmt, params=None):
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass


class _FakeOwnershipEngine:
    @asynccontextmanager
    async def connect(self):
        yield _FakeOwnershipConn()


class _RecordingSession:
    def __init__(self, committed_rows: list[tuple]):
        self._committed_rows = committed_rows
        self._staged: list[tuple] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, stmt, params=None):
        res = _fake_execute_result(stmt)
        if "INSERT INTO telemetry" in str(stmt):
            self._staged.extend(res.all())
        return res

    async def scalar(self, stmt, params=None):
        return None

    async def commit(self):
        self._committed_rows.extend(self._staged)
        self._staged.clear()

    async def rollback(self):
        self._staged.clear()


@pytest.mark.asyncio
async def test_planned_shutdown_drains_buffered_observations_before_releasing_lease(
    monkeypatch,
):
    """Planned stop() stops intake and drains buffer+writer under the active lease."""
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)

    committed_rows: list[tuple] = []
    lease_released = {"released": False}

    class _FakeLease:
        async def fence(self, session):
            if lease_released["released"]:
                raise WorkerOwnershipLost("lease already released")

        async def release(self, conn):
            lease_released["released"] = True

    monkeypatch.setattr(
        collector_module, "get_async_engine", lambda: _FakeOwnershipEngine()
    )
    monkeypatch.setattr(
        collector_module.WorkerOwnership,
        "acquire",
        AsyncMock(return_value=_FakeLease()),
    )

    settings = SystemLiveSettings(
        SYSTEM_LIVE_ALLOWED_HOSTS=["b1.example"],
        COLLECTION_BATCH_SIZE=100,
        COLLECTION_FLUSH_INTERVAL_SECONDS=30.0,
        COLLECTION_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS=5.0,
    )
    collector = SystemCollector(
        settings=settings,
        session_factory=lambda: _RecordingSession(committed_rows),
    )
    monkeypatch.setattr(
        collector, "_listen_for_reconnects", AsyncMock(return_value=AsyncMock())
    )

    await collector.start()
    try:
        for _ in range(50):
            if collector.ownership is not None:
                break
            await asyncio.sleep(0.01)
        assert collector.ownership is not None

        collector._configure_sources(_single_broker_catalog("gen-drain"))
        worker = _FakeWorker.instances[0]
        worker.on_message("t/1", b"21.5", False)
        worker.on_message("t/1", b"22.5", False)
    finally:
        await collector.stop()

    assert worker.stopped is True
    assert lease_released["released"] is True
    assert len(committed_rows) == 2


@pytest.mark.asyncio
async def test_lease_loss_fences_writes_immediately_without_draining(monkeypatch):
    """When WorkerOwnershipLost fires, no further observations may commit."""
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)

    committed_rows: list[tuple] = []

    class _LosingLease:
        async def fence(self, session):
            raise WorkerOwnershipLost("lease lost")

        async def release(self, conn):
            pass

    monkeypatch.setattr(
        collector_module, "get_async_engine", lambda: _FakeOwnershipEngine()
    )
    monkeypatch.setattr(
        collector_module.WorkerOwnership,
        "acquire",
        AsyncMock(return_value=_LosingLease()),
    )

    settings = SystemLiveSettings(
        SYSTEM_LIVE_ALLOWED_HOSTS=["b1.example"],
        COLLECTION_BATCH_SIZE=1,
        COLLECTION_FLUSH_INTERVAL_SECONDS=0.02,
    )
    collector = SystemCollector(
        settings=settings,
        session_factory=lambda: _RecordingSession(committed_rows),
    )
    monkeypatch.setattr(
        collector, "_listen_for_reconnects", AsyncMock(return_value=AsyncMock())
    )

    collector._configure_sources(_single_broker_catalog("gen-fence"))
    _FakeWorker.instances[0].on_message("t/1", b"99.0", False)

    with pytest.raises(ExceptionGroup) as exc_info:
        await collector._run_owned()
    assert any(isinstance(e, WorkerOwnershipLost) for e in exc_info.value.exceptions)
    assert committed_rows == []
