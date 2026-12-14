"""Services log in as roles that cannot become the database superuser."""

from datetime import UTC, datetime

import pytest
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
    result = _provision(disposable_database)
    assert result["roles"] == [CORE_ROLE, RADAR_ROLE]
    # Provisioning is idempotent when run repeatedly on an initialized database.
    assert _provision(disposable_database)["roles"] == [CORE_ROLE, RADAR_ROLE]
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


def test_radar_role_can_exercise_full_runtime_read_and_write_tables(
    disposable_database,
):
    """Verify aberration_radar reads telemetry and writes runtime output tables."""
    _provision(disposable_database)
    core = _login(disposable_database, CORE_ROLE, CORE_PASSWORD)
    radar = _login(disposable_database, RADAR_ROLE, RADAR_PASSWORD)
    now = datetime.now(UTC)
    try:
        with core.begin() as connection:
            apply_migrations(connection)
            connection.execute(
                text(
                    "INSERT INTO services "
                    "(id, service_name, topics, operational_stage, operational_status) "
                    "VALUES ('svc-role', 'svc-role', '[]'::json, "
                    "'operational', '{}'::jsonb)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO telemetry (reading_id, timestamp, received_at, value) "
                    "VALUES ('room.temp', :at, :at, 22.5)"
                ),
                {"at": now},
            )
        with radar.begin() as connection:
            assert connection.scalar(text("SELECT count(*) FROM telemetry")) == 1
            connection.execute(
                text(
                    "INSERT INTO anomalies "
                    "(alarm_id, timestamp, service_id, reading_ids, readings_key, "
                    "anomaly_type, anomaly_value) "
                    "VALUES ('alm-1', :at, 'svc-role', '[\"room.temp\"]'::jsonb, "
                    "'k1', 'score', 0.99)"
                ),
                {"at": now},
            )
            connection.execute(
                text(
                    "INSERT INTO alarm_notifications (alarm_id, timestamp) "
                    "VALUES ('alm-1', :at)"
                ),
                {"at": now},
            )
            connection.execute(
                text(
                    "INSERT INTO radar_runtime_checkpoints "
                    "(service_id, format_version, configuration_fingerprint, "
                    "runtime_fingerprint, processed_count, saved_at, payload, "
                    "signature) "
                    "VALUES ('svc-role', 1, 'cfg', 'rt', 1, :at, E'\\\\x01', 'sig')"
                ),
                {"at": now},
            )
            assert connection.scalar(text("SELECT count(*) FROM anomalies")) == 1
            assert (
                connection.scalar(text("SELECT count(*) FROM alarm_notifications")) == 1
            )
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM radar_runtime_checkpoints")
                )
                == 1
            )
    finally:
        core.dispose()
        radar.dispose()


def test_core_migrations_grant_radar_new_tables(disposable_database):
    _provision(disposable_database)
    core = _login(disposable_database, CORE_ROLE, CORE_PASSWORD)
    radar = _login(disposable_database, RADAR_ROLE, RADAR_PASSWORD)
    try:
        with core.begin() as connection:
            apply_migrations(connection)
            connection.exec_driver_sql("CREATE TABLE later_table (id int)")
            apply_migrations(connection)
        with radar.connect() as connection:
            connection.execute(text("SELECT count(*) FROM later_table"))
    finally:
        core.dispose()
        radar.dispose()
