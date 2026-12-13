"""Durability, atomicity, fencing, and backpressure tests for TelemetryWriter."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.worker_ownership import WorkerOwnershipLost
from off_key_domain.services.collection.models import (
    CollectionStateUpdate,
    CollectionWriteItem,
    SourceStampToken,
    TelemetryRecord,
)
from off_key_domain.services.collection.writer import TelemetryWriter
from sqlalchemy.exc import DBAPIError, OperationalError


def _item(
    reading_id: str,
    value: float | None,
    ts: datetime,
    *,
    numeric: bool = True,
    token: SourceStampToken | None = None,
) -> CollectionWriteItem:
    return CollectionWriteItem(
        telemetry=TelemetryRecord(
            reading_id=reading_id,
            timestamp=ts,
            value=value,
            created=ts,
        )
        if numeric
        else None,
        state=CollectionStateUpdate(
            reading_id=reading_id,
            value=value if numeric else True,
            received_at=ts,
            is_snapshot=not numeric,
        ),
        stamp_token=token,
    )


class _FakeSession:
    def __init__(self, state: dict, *, fail_commits: int = 0, fail_sqlstate: str = ""):
        self._state = state
        self._fail_commits = fail_commits
        self._fail_sqlstate = fail_sqlstate
        self._staged_sql: list[str] = []
        self._staged_params: list[dict] = []
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if self._fail_sqlstate and "INSERT INTO telemetry" in sql:
            orig = type("PgErr", (Exception,), {"sqlstate": self._fail_sqlstate})()
            raise DBAPIError(sql, params, orig)
        self._staged_sql.append(sql)
        if params:
            self._staged_params.append(dict(params))
        rows: list[tuple] = []
        if "INSERT INTO telemetry" in sql:
            multi = getattr(stmt, "_multi_values", None) or ()
            for batch in multi:
                for row in batch:
                    by_name = {getattr(k, "key", k): v for k, v in row.items()}
                    rows.append((by_name["reading_id"], by_name["timestamp"]))
        return type(
            "Result", (), {"rowcount": len(rows) or 1, "all": lambda _s: rows}
        )()

    async def commit(self):
        if self._state["remaining_failures"] > 0:
            self._state["remaining_failures"] -= 1
            raise OperationalError("COMMIT", {}, Exception("db down"))
        self.committed = True
        self._state["committed_txs"].append(
            (list(self._staged_sql), list(self._staged_params))
        )

    async def rollback(self):
        self.rolled_back = True
        self._staged_sql.clear()
        self._staged_params.clear()


@pytest.mark.asyncio
async def test_atomic_commit_writes_telemetry_and_state_in_one_tx_and_recovers():
    """Failed commits expose neither telemetry nor collection_state."""
    db_state = {"remaining_failures": 2, "committed_txs": []}
    committed_callbacks: list[list[CollectionWriteItem]] = []

    def factory():
        return _FakeSession(db_state)

    writer = TelemetryWriter(
        factory,
        batch_size=10,
        batch_timeout=0.05,
        retry_base_delay=0.01,
        retry_max_delay=0.02,
        on_committed=committed_callbacks.append,
    )
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    token = SourceStampToken(reading_id="temp", stamp="s1", token_id=1)

    await writer.start()
    try:
        await writer.write_item(_item("temp", 21.5, t0, token=token))
        await writer.drain()
    finally:
        await writer.stop(drain=True)

    # Exactly ONE transaction committed: lock + telemetry + collection_state.
    assert len(db_state["committed_txs"]) == 1
    sqls, params = db_state["committed_txs"][0]
    assert any("pg_advisory_xact_lock" in s for s in sqls)
    assert any(p.get("key") == TELEMETRY_LOG_LOCK for p in params)
    assert any("INSERT INTO telemetry" in s for s in sqls)
    assert any("INSERT INTO collection_state" in s for s in sqls)
    # Post-commit callback fired exactly once, only after commit succeeded.
    assert len(committed_callbacks) == 1
    assert committed_callbacks[0][0].stamp_token == token


@pytest.mark.asyncio
async def test_state_only_batch_skips_telemetry_log_lock():
    db_state = {"remaining_failures": 0, "committed_txs": []}
    writer = TelemetryWriter(
        lambda: _FakeSession(db_state),
        batch_size=10,
        batch_timeout=0.05,
    )
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    await writer.start()
    try:
        await writer.write_item(_item("door", None, t0, numeric=False))
        await writer.drain()
    finally:
        await writer.stop(drain=True)

    assert len(db_state["committed_txs"]) == 1
    sqls, _ = db_state["committed_txs"][0]
    assert not any("pg_advisory_xact_lock" in s for s in sqls)
    assert not any("INSERT INTO telemetry" in s for s in sqls)
    assert any("INSERT INTO collection_state" in s for s in sqls)


@pytest.mark.asyncio
async def test_permanent_record_error_isolates_bad_row_and_commits_valid_rows():
    db_state = {"remaining_failures": 0, "committed_txs": []}
    call_count = 0
    rejected: list[CollectionWriteItem] = []

    class _SelectiveSession(_FakeSession):
        async def execute(self, stmt, params=None):
            nonlocal call_count
            sql = str(stmt)
            if "INSERT INTO telemetry" in sql:
                call_count += 1
                # Fail batch (1) and bad row (2); pass good row (3).
                if call_count in {1, 2}:
                    orig = type("PgErr", (Exception,), {"sqlstate": "22P02"})()
                    raise DBAPIError(sql, params, orig)
            return await super().execute(stmt, params)

    writer = TelemetryWriter(
        lambda: _SelectiveSession(db_state),
        batch_size=2,
        batch_timeout=0.05,
        on_rejected=rejected.append,
    )
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    bad = _item("bad", float("nan"), t0)
    good = _item("good", 19.5, t0 + timedelta(seconds=1))

    await writer.start()
    try:
        await writer.write_items([bad, good])
        await writer.drain()
    finally:
        await writer.stop(drain=True)

    assert writer.total_records_rejected == 1
    assert rejected == [bad]
    assert len(db_state["committed_txs"]) == 1


@pytest.mark.asyncio
async def test_ownership_loss_aborts_writer_immediately_without_retrying():
    db_state = {"remaining_failures": 0, "committed_txs": []}
    fence = AsyncMock(side_effect=WorkerOwnershipLost("stolen"))
    ownership = type("Lease", (), {"fence": fence})()

    writer = TelemetryWriter(
        lambda: _FakeSession(db_state),
        batch_size=1,
        batch_timeout=0.05,
        retry_base_delay=0.01,
    )
    writer.ownership = ownership
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    await writer.start()
    try:
        await writer.write_item(_item("temp", 10.0, t0))
        with pytest.raises(WorkerOwnershipLost):
            await writer.drain()
    finally:
        await writer.stop(drain=False)

    assert fence.await_count == 1
    assert db_state["committed_txs"] == []
    assert isinstance(writer.fatal_error, WorkerOwnershipLost)


@pytest.mark.asyncio
async def test_bounded_backpressure_during_db_outage():
    """Pending batch stays bounded at batch_size and signals retrying on DB outage."""
    db_state = {"remaining_failures": 999, "committed_txs": []}
    writer = TelemetryWriter(
        lambda: _FakeSession(db_state),
        batch_size=2,
        batch_timeout=0.02,
        retry_base_delay=0.05,
        retry_max_delay=0.05,
    )
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    await writer.start()
    try:
        for i in range(2):
            await writer.write_item(_item("temp", float(i), t0 + timedelta(seconds=i)))
        for _ in range(50):
            if writer.processing_batches and writer.is_retrying:
                break
            await asyncio.sleep(0.01)
        assert writer.is_retrying

        for i in range(2, 4):
            await writer.write_item(_item("temp", float(i), t0 + timedelta(seconds=i)))

        assert writer.queued_records == 4 == writer.queue_capacity
        assert writer.available_capacity == 0
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.02):
                await writer.wait_for_capacity()
    finally:
        uncommitted = await writer.stop(drain=False)

    assert len(uncommitted) == 4
