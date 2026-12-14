"""Current-schema migration bootstrap and database declaration checks."""

from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aberration_core.roles import wait_and_apply_migrations
from off_key_core.db.migrate import MigrationLockBusyError
from off_key_core.db.models import MonitoringEvidence, MonitoringService
from off_key_core.db.schema import bootstrap_schema, validate_existing_schema
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, RuntimeError("obsolete schema")])
async def test_bootstrap_runs_ledger_migrations_and_propagates_errors(failure):
    connection = MagicMock()

    @contextmanager
    def begin():
        yield connection

    engine = MagicMock()
    engine.begin = begin
    apply_mock = MagicMock(
        side_effect=failure
        if failure is not None
        else (lambda _conn: {"fresh": True, "applied": ["000_baseline.sql"]})
    )
    with (
        patch("aberration_core.roles.get_engine", return_value=engine),
        patch("aberration_core.roles.apply_migrations", apply_mock),
    ):
        if failure is None:
            result = await wait_and_apply_migrations(max_retries=1, delay=0)
            assert result == {"fresh": True, "applied": ["000_baseline.sql"]}
        else:
            with pytest.raises(RuntimeError, match="obsolete schema"):
                await wait_and_apply_migrations(max_retries=1, delay=0)
    apply_mock.assert_called_once_with(connection)


def test_unsupported_schema_is_rejected_before_any_ddl():
    connection = MagicMock()
    inspector = MagicMock()
    inspector.get_table_names.return_value = ["anomalies"]
    inspector.get_columns.return_value = [{"name": "obsolete_column"}]
    inspector.get_pk_constraint.return_value = {"constrained_columns": [], "name": None}
    inspector.get_check_constraints.return_value = []
    inspector.get_foreign_keys.return_value = []
    with (
        patch("off_key_core.db.schema.inspect", return_value=inspector),
        pytest.raises(RuntimeError, match=r"Unsupported schema.*anomalies"),
    ):
        bootstrap_schema(connection)
    connection.execute.assert_not_called()


def test_empty_schema_is_supported():
    inspector = MagicMock()
    inspector.get_table_names.return_value = []
    with patch("off_key_core.db.schema.inspect", return_value=inspector):
        validate_existing_schema(MagicMock())


def test_monitoring_service_operational_status_uses_postgresql_jsonb():
    ddl = str(
        CreateTable(MonitoringService.__table__).compile(dialect=postgresql.dialect())
    )

    assert "operational_status JSONB" in ddl


def test_monitoring_evidence_tracker_results_uses_postgresql_jsonb():
    ddl = str(
        CreateTable(MonitoringEvidence.__table__).compile(dialect=postgresql.dialect())
    )

    tracker_results_ddl = next(
        line for line in ddl.splitlines() if "tracker_results" in line
    )
    assert "JSONB" in tracker_results_ddl
    assert "DEFAULT '[]'" in tracker_results_ddl
    assert "NOT NULL" in tracker_results_ddl


def test_monitoring_evidence_input_timestamps_uses_required_postgresql_jsonb():
    ddl = str(
        CreateTable(MonitoringEvidence.__table__).compile(dialect=postgresql.dialect())
    )
    input_timestamps_ddl = next(
        line for line in ddl.splitlines() if "input_timestamps" in line
    )
    assert "JSONB" in input_timestamps_ddl
    assert "NOT NULL" in input_timestamps_ddl


def test_monitoring_evidence_strategy_payload_ddl_supports_both_lanes():
    ddl = str(
        CreateTable(MonitoringEvidence.__table__).compile(dialect=postgresql.dialect())
    )

    assert "strategy TEXT DEFAULT 'static_baseline' NOT NULL" in ddl
    assert "p_value FLOAT" in ddl
    assert "p_value FLOAT NOT NULL" not in ddl
    assert "anomaly_score FLOAT" in ddl
    assert "ck_monitoring_evidence_strategy_payload" in ddl
    assert "'Infinity'::double precision" in ddl


@pytest.mark.asyncio
async def test_database_wait_retries_until_the_connection_answers():
    attempts = 0
    connection = MagicMock()

    @contextmanager
    def begin():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionError("not ready")
        yield connection

    engine = MagicMock()
    engine.begin = begin
    sleep = AsyncMock()
    apply_mock = MagicMock(return_value={"fresh": False, "applied": []})
    with (
        patch("aberration_core.roles.get_engine", return_value=engine),
        patch("aberration_core.roles.apply_migrations", apply_mock),
    ):
        await wait_and_apply_migrations(max_retries=3, delay=2.0, sleep=sleep)
    assert sleep.await_args_list == [((2.0,),), ((2.0,),)]
    apply_mock.assert_called_once_with(connection)


@pytest.mark.asyncio
async def test_database_wait_raises_after_exhausting_retries():
    @contextmanager
    def begin():
        raise ConnectionError("offline")
        yield  # pragma: no cover

    engine = MagicMock()
    engine.begin = begin
    sleep = AsyncMock()
    with (
        patch("aberration_core.roles.get_engine", return_value=engine),
        pytest.raises(RuntimeError, match="Database not available after 2 attempts"),
    ):
        await wait_and_apply_migrations(max_retries=2, delay=0.5, sleep=sleep)
    assert sleep.await_args_list == [((0.5,),)]


@pytest.mark.asyncio
async def test_migration_waits_while_another_upgrade_holds_the_lock():
    connection = MagicMock()

    @contextmanager
    def begin():
        yield connection

    engine = MagicMock()
    engine.begin = begin
    sleep = AsyncMock()
    apply_mock = MagicMock(
        side_effect=[
            MigrationLockBusyError("Another database upgrade is in progress"),
            {"fresh": False, "applied": []},
        ]
    )
    with (
        patch("aberration_core.roles.get_engine", return_value=engine),
        patch("aberration_core.roles.apply_migrations", apply_mock),
    ):
        result = await wait_and_apply_migrations(max_retries=3, delay=1.0, sleep=sleep)
    assert result == {"fresh": False, "applied": []}
    assert apply_mock.call_count == 2
    assert sleep.await_args_list == [((1.0,),)]


@pytest.mark.asyncio
async def test_other_migration_errors_are_not_retried():
    connection = MagicMock()

    @contextmanager
    def begin():
        yield connection

    engine = MagicMock()
    engine.begin = begin
    sleep = AsyncMock()
    apply_mock = MagicMock(side_effect=ValueError("history differs"))
    with (
        patch("aberration_core.roles.get_engine", return_value=engine),
        patch("aberration_core.roles.apply_migrations", apply_mock),
        pytest.raises(ValueError, match="history differs"),
    ):
        await wait_and_apply_migrations(max_retries=3, delay=1.0, sleep=sleep)
    apply_mock.assert_called_once()
    sleep.assert_not_awaited()
