"""Unit tests for SystemCollector durability, backpressure and supervision."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock

import pytest
from off_key_core.schemas.system import SystemDocument
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.services.collection import collector as collector_module
from off_key_domain.services.collection.collector import (
    RETRY_HINT,
    SystemCollector,
)


def _fake_execute_result(stmt):
    rows: list[tuple] = []
    if "INSERT INTO telemetry" in str(stmt):
        multi = getattr(stmt, "_multi_values", None) or ()
        for batch in multi:
            for row in batch:
                by_name = {getattr(k, "key", k): v for k, v in row.items()}
                rows.append((by_name["reading_id"], by_name["timestamp"]))
    return SimpleNamespace(rowcount=len(rows) or 1, all=lambda: rows)


def _http_catalog(*, mode: str = "sample", interval: int = 1):
    document = SystemDocument.model_validate(
        {
            "connections": [
                {
                    "id": "api",
                    "label": "API",
                    "protocol": "http",
                    "host": "api.example",
                    "port": 443,
                    "tls": True,
                }
            ],
            "devices": [{"id": "dev", "label": "Dev", "connection_id": "api"}],
            "streams": [
                {
                    "id": "temp",
                    "label": "Temperature",
                    "connection_id": "api",
                    "device_id": "dev",
                    "topic": "/v1/status",
                    "payload_pointer": "/value",
                    "timestamp_pointer": "/measured_at",
                    "value_type": "number",
                    "policy": {"mode": mode, "interval_seconds": interval},
                }
            ],
        }
    )
    return SystemCollectionDefinition(
        document=document, bindings=build_bindings(document), generation="gen-http"
    )


def _mqtt_catalog(*, mode: str = "original", interval: int = 10, label: str = "Temp"):
    document = SystemDocument.model_validate(
        {
            "connections": [
                {"id": "broker", "label": "Broker", "host": "broker.example"}
            ],
            "devices": [{"id": "dev", "label": "Dev", "connection_id": "broker"}],
            "streams": [
                {
                    "id": "temp",
                    "label": label,
                    "connection_id": "broker",
                    "device_id": "dev",
                    "topic": "site/temp",
                    "value_type": "number",
                    "policy": {"mode": mode, "interval_seconds": interval},
                }
            ],
        }
    )
    return SystemCollectionDefinition(
        document=document, bindings=build_bindings(document), generation="gen-mqtt"
    )


class _FakeWorker:
    instances: ClassVar[list["_FakeWorker"]] = []

    def __init__(
        self,
        connection,
        topics,
        credential,
        on_message,
        on_state,
        proxy=None,
        guarded=False,
        session_id=None,
        on_gap=None,
    ):
        self.session_id = session_id
        self.on_gap = on_gap
        self.connection = connection
        self.topics = topics
        self.on_message = on_message
        self.on_state = on_state
        self.started = False
        self.stopped = False
        _FakeWorker.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


@pytest.mark.asyncio
async def test_http_timestamp_pointer_advances_strictly_after_db_commit(monkeypatch):
    """Ack-after-commit: failed/dropped writes never advance committed_stamps."""
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "HttpPollWorker", _FakeWorker)
    settings = SystemLiveSettings(
        SYSTEM_HTTP_ALLOWED_ORIGINS=["https://api.example:443"],
        COLLECTION_BATCH_SIZE=2,
        COLLECTION_FLUSH_INTERVAL_SECONDS=0.05,
    )
    committed_batches: list = []
    fail_first = {"fail": True}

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
            if fail_first["fail"]:
                fail_first["fail"] = False
                raise RuntimeError("transient db error")
            committed_batches.append(True)

        async def rollback(self):
            pass

    collector = SystemCollector(settings=settings, session_factory=lambda: _Session())
    collector.writer.retry_base_delay = 0.01
    collector._configure_sources(_http_catalog())
    worker = _FakeWorker.instances[0]

    ts_1 = (
        (datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2))
        .isoformat()
        .replace("+00:00", "Z")
    )
    ts_2 = (
        (datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1))
        .isoformat()
        .replace("+00:00", "Z")
    )
    payload_1 = json.dumps({"measured_at": ts_1, "value": 21.0}).encode()
    worker.on_message("/v1/status", payload_1, False)

    # While uncommitted in buffer, committed_stamps has NOT advanced yet.
    assert "temp" not in collector._committed_stamps
    assert collector._waiting_stamps["temp"].stamp == ts_1

    # If the buffer is paused before commit, waiting_stamps clears and the same
    # poll is accepted again.
    dropped = collector.buffer.pause()
    collector._release_stamp_tokens(dropped)
    assert "temp" not in collector._waiting_stamps
    assert "temp" not in collector._committed_stamps

    collector.buffer.configure(_http_catalog(), now=0.0)
    worker.on_message("/v1/status", payload_1, False)
    assert collector.buffer.metrics()["sample_slots"] == 1

    # Start writer and emit: first attempt fails, retry succeeds -> stamp commits!
    await collector.writer.start()
    try:
        assert await collector._emit_once() == 1
        await collector.writer.drain()
    finally:
        await collector.writer.stop(drain=True)

    assert len(committed_batches) == 1
    assert collector._committed_stamps["temp"] == ts_1
    assert "temp" not in collector._waiting_stamps

    # Re-polling the same timestamp is now deduplicated cleanly.
    worker.on_message("/v1/status", payload_1, False)
    assert collector.buffer.metrics()["sample_slots"] == 0

    # A new timestamp IS accepted.
    payload_2 = json.dumps({"measured_at": ts_2, "value": 22.0}).encode()
    worker.on_message("/v1/status", payload_2, False)
    assert collector.buffer.metrics()["sample_slots"] == 1


def test_monotonic_microsecond_timestamps_preserved_under_burst(monkeypatch):
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)
    settings = SystemLiveSettings(SYSTEM_LIVE_ALLOWED_HOSTS=["broker.example"])
    collector = SystemCollector(settings=settings, session_factory=lambda: AsyncMock())
    collector._configure_sources(_mqtt_catalog())
    worker = _FakeWorker.instances[0]

    fixed_ns = 1_700_000_000_000_000_000
    monkeypatch.setattr(collector_module.time, "time_ns", lambda: fixed_ns)

    for value in (b"1.0", b"2.0", b"3.0"):
        worker.on_message("site/temp", value, False)

    taken = collector.buffer.take()
    timestamps = [obs.received_at for obs in taken]
    assert len(timestamps) == 3
    assert timestamps[0] < timestamps[1] < timestamps[2]
    assert (timestamps[1] - timestamps[0]).microseconds == 1
    assert (timestamps[2] - timestamps[1]).microseconds == 1


async def _wait_until(predicate, *, steps: int = 100, delay: float = 0.01) -> None:
    for _ in range(steps):
        if await predicate():
            return
        await asyncio.sleep(delay)
    raise AssertionError("Condition was not met in time")


class _OutageSession:
    def __init__(self, allow_commit: dict[str, bool], committed_rows: list[int]):
        self._allow = allow_commit
        self._committed = committed_rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, stmt, params=None):
        return _fake_execute_result(stmt)

    async def commit(self):
        if not self._allow["ok"]:
            raise RuntimeError("db offline")
        self._committed.append(1)

    async def rollback(self):
        pass


@pytest.mark.asyncio
async def test_db_outage_applies_backpressure_into_buffer_and_reports_gaps(monkeypatch):
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)
    settings = SystemLiveSettings(
        SYSTEM_LIVE_ALLOWED_HOSTS=["broker.example"],
        COLLECTION_BATCH_SIZE=2,
        COLLECTION_FLUSH_INTERVAL_SECONDS=0.02,
        COLLECTION_DB_RETRY_BASE_SECONDS=0.05,
        COLLECTION_DB_RETRY_MAX_SECONDS=0.05,
    )
    allow_commit = {"ok": False}
    committed_rows: list[int] = []
    collector = SystemCollector(
        settings=settings,
        session_factory=lambda: _OutageSession(allow_commit, committed_rows),
    )
    collector.buffer._capacity = 3
    collector._configure_sources(_mqtt_catalog())
    worker = _FakeWorker.instances[0]

    await collector.writer.start()
    try:
        for v in range(2):
            worker.on_message("site/temp", str(v).encode(), False)
        assert await collector._emit_once() == 2
        await _wait_until(lambda: asyncio.sleep(0, result=collector.writer.is_retrying))

        for v in range(2, 4):
            worker.on_message("site/temp", str(v).encode(), False)
        assert await collector._emit_once() == 2
        assert collector.writer.available_capacity == 0

        # 3 fit in buffer capacity; 2 drop with explicit gap telemetry.
        for v in range(4, 9):
            worker.on_message("site/temp", str(v).encode(), False)
        assert await collector._emit_once() == 0

        diag = collector.diagnostics.snapshot()
        assert diag["database_retrying"] is True
        assert diag["original_queue"] == 3
        assert diag["coverage_gaps"] == 2
        assert diag["last_gap_at"] is not None

        allow_commit["ok"] = True

        async def drained() -> bool:
            await collector._emit_once()
            return (
                collector.buffer.metrics()["original_queue"] == 0
                and collector.writer.queued_records == 0
            )

        await _wait_until(drained, delay=0.02)
        await collector.writer.drain()
    finally:
        await collector.writer.stop(drain=True)

    assert collector.buffer.metrics()["original_queue"] == 0
    assert collector.writer.queued_records == 0
    assert len(committed_rows) >= 3


@pytest.mark.asyncio
async def test_supervision_timeout_backoff_and_manual_reconnect(monkeypatch):
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)
    now = [100.0]
    settings = SystemLiveSettings(
        SYSTEM_LIVE_ALLOWED_HOSTS=["broker.example"],
        SYSTEM_COLLECTION_CONNECT_TIMEOUT_SECONDS=10,
        SYSTEM_COLLECTION_RETRY_SECONDS=30,
    )
    collector = SystemCollector(
        clock=lambda: now[0], settings=settings, session_factory=lambda: AsyncMock()
    )
    collector._configure_sources(_mqtt_catalog())
    first_worker = _FakeWorker.instances[0]

    # Advance past connect timeout -> retires client and schedules quiet retry.
    now[0] = 115.0
    await collector._supervise()
    assert first_worker.stopped is True
    assert collector.states["broker"]["state"] == "error"
    assert RETRY_HINT in collector.states["broker"]["message"]

    # Manual reconnect immediately starts a fresh client and clears backoff.
    assert await collector.reconnect("broker") is True
    assert len(_FakeWorker.instances) == 2
    assert "broker" not in collector.retries
    second_worker = _FakeWorker.instances[1]
    second_worker.on_state("connected", None)
    assert collector.states["broker"]["state"] == "connected"

    # Late callback from retired first worker is ignored.
    first_worker.on_state("error", "late failure")
    assert collector.states["broker"]["state"] == "connected"


@pytest.mark.asyncio
async def test_cosmetic_revision_change_adopts_without_restarting_workers(monkeypatch):
    _FakeWorker.instances.clear()
    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)
    settings = SystemLiveSettings(SYSTEM_LIVE_ALLOWED_HOSTS=["broker.example"])

    class _Session:
        async def scalar(self, stmt):

            return "test-installation"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, stmt, params=None):
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            pass

    collector = SystemCollector(settings=settings, session_factory=lambda: _Session())
    await collector.writer.start()
    try:
        cat1 = _mqtt_catalog(label="Temperature")
        row1 = SimpleNamespace(revision=1, document=cat1.model_dump(mode="json"))
        await collector._reconcile_row(row1)
        assert len(_FakeWorker.instances) == 1
        assert collector.revision == 1

        # Cosmetic label change keeps same runtime_fingerprint -> no worker restart.
        cat2 = _mqtt_catalog(label="Sensor Temperature")
        row2 = SimpleNamespace(revision=2, document=cat2.model_dump(mode="json"))
        await collector._reconcile_row(row2)
        assert len(_FakeWorker.instances) == 1
        assert not _FakeWorker.instances[0].stopped
        assert collector.revision == 2
        assert collector.collection_state["revision"] == 2
    finally:
        await collector.writer.stop(drain=True)
