"""A monitor's stored active flag goes; desired state and stop request remain."""

from off_key_core.db.migrate import apply_migrations, migration_files
from sqlalchemy import inspect, text

MIGRATION = "010_derived_monitor_status.sql"


def test_the_stored_monitor_status_column_is_dropped(disposable_database):
    migrations = migration_files()
    with disposable_database.begin() as connection:
        apply_migrations(
            connection, {k: v for k, v in migrations.items() if k < MIGRATION}
        )
        connection.execute(
            text("ALTER TABLE services ADD COLUMN status BOOLEAN DEFAULT TRUE")
        )
    with disposable_database.begin() as connection:
        applied = apply_migrations(
            connection, {k: v for k, v in migrations.items() if k <= MIGRATION}
        )
        assert applied["applied"] == [MIGRATION]
    columns = {
        item["name"] for item in inspect(disposable_database).get_columns("services")
    }
    assert "status" not in columns
    assert {"desired_state", "stop_requested_at"} <= columns
