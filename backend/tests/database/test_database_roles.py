"""Services log in as roles that cannot become the database superuser."""

from datetime import UTC, datetime

import pytest
from off_key_core.config.telemetry import get_telemetry_settings
from off_key_core.db.migrate import apply_migrations
from off_key_core.db.roles import (
    CORE_ROLE,
    RADAR_DENIED_TABLES,
    RADAR_ROLE,
    provision_roles,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

CORE_PASSWORD = "core-test-password-3f9a1c"
RADAR_PASSWORD = "radar-test-password-7b2e4d"


def _login(admin, role: str, password: str):
    return create_engine(admin.url.set(username=role, password=password))


def _provision(admin) -> dict:
    with admin.begin() as connection:
        return provision_roles(
            connection, core_password=CORE_PASSWORD, radar_password=RADAR_PASSWORD
        )


def _assert_radar_is_confined(core, radar) -> None:
    with core.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO telemetry (reading_id, timestamp, value) "
                "VALUES ('room.temperature', :at, 21.5)"
            ),
            {"at": datetime.now(UTC)},
        )
    with radar.connect() as connection:
        assert not connection.scalar(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        )
        assert connection.scalar(text("SELECT count(*) FROM telemetry")) == 1
        assert connection.scalar(
            text(
                "SELECT count(*) FROM timescaledb_information.chunks "
                "WHERE hypertable_name = 'telemetry'"
            )
        )
        connection.execute(text("SELECT count(*) FROM services"))
        connection.execute(text("SELECT count(*) FROM radar_workloads"))
    for statement in (
        *(f"SELECT 1 FROM {table} LIMIT 1" for table in RADAR_DENIED_TABLES),
        "CREATE TABLE radar_owned (id int)",
        "ALTER TABLE telemetry ADD COLUMN extra int",
        "DROP TABLE services",
        "COPY (SELECT 1) TO PROGRAM 'true'",
        "SELECT pg_read_file('/etc/hostname')",
    ):
        with radar.begin() as connection, pytest.raises(ProgrammingError):
            connection.exec_driver_sql(statement)


def _assert_core_cannot_escape(core) -> None:
    with core.connect() as connection:
        assert not connection.scalar(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        )
    for statement in (
        "COPY (SELECT 1) TO PROGRAM 'true'",
        "SELECT pg_read_file('/etc/hostname')",
        "CREATE ROLE intruder SUPERUSER",
    ):
        with core.begin() as connection, pytest.raises(ProgrammingError):
            connection.exec_driver_sql(statement)


def test_a_fresh_database_is_migrated_by_the_core_role(disposable_database):
    _provision(disposable_database)
    core = _login(disposable_database, CORE_ROLE, CORE_PASSWORD)
    radar = _login(disposable_database, RADAR_ROLE, RADAR_PASSWORD)
    try:
        with core.begin() as connection:
            assert apply_migrations(connection)["fresh"]
        _assert_radar_is_confined(core, radar)
        _assert_core_cannot_escape(core)
    finally:
        core.dispose()
        radar.dispose()


def test_a_superuser_built_schema_is_handed_to_the_core_role(
    disposable_database, monkeypatch
):
    monkeypatch.setenv("TELEMETRY_STORAGE_CAP_GB", "5")
    get_telemetry_settings.cache_clear()
    with disposable_database.begin() as connection:
        apply_migrations(connection)

    result = _provision(disposable_database)
    assert result["moved"] > 0
    assert _provision(disposable_database)["moved"] == 0

    core = _login(disposable_database, CORE_ROLE, CORE_PASSWORD)
    radar = _login(disposable_database, RADAR_ROLE, RADAR_PASSWORD)
    try:
        with core.begin() as connection:
            assert apply_migrations(connection)["applied"] == []
            assert not connection.scalar(
                text(
                    "SELECT count(*) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE (n.nspname = 'public' OR c.relname ~ "
                    "'^_(hyper|materialized_hypertable|compressed_hypertable)_') "
                    "AND c.relkind IN ('r', 'p', 'v', 'm') "
                    "AND c.relowner <> CAST(:core AS regrole)"
                ),
                {"core": CORE_ROLE},
            )
            assert connection.scalars(
                text(
                    "SELECT DISTINCT owner FROM timescaledb_information.jobs "
                    "WHERE job_id >= 1000"
                )
            ).all() == [CORE_ROLE]
        monkeypatch.delenv("TELEMETRY_STORAGE_CAP_GB")
        get_telemetry_settings.cache_clear()
        with core.begin() as connection:
            apply_migrations(connection)
            assert not connection.scalar(
                text(
                    "SELECT count(*) FROM timescaledb_information.jobs "
                    "WHERE proc_name = 'off_key_storage_cap'"
                )
            )
        _assert_radar_is_confined(core, radar)
    finally:
        get_telemetry_settings.cache_clear()
        core.dispose()
        radar.dispose()


def test_a_superuser_bootstrap_still_grants_radar_new_tables(disposable_database):
    _provision(disposable_database)
    with disposable_database.begin() as connection:
        apply_migrations(connection)
        connection.exec_driver_sql("CREATE TABLE later_table (id int)")
        apply_migrations(connection)
    radar = _login(disposable_database, RADAR_ROLE, RADAR_PASSWORD)
    try:
        with radar.connect() as connection:
            connection.execute(text("SELECT count(*) FROM later_table"))
    finally:
        radar.dispose()
