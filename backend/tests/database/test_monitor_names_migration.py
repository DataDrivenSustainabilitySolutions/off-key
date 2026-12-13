"""Monitor columns and saved launches lose their container and MQTT names."""

from off_key_core.db.migrate import apply_migrations, migration_files
from sqlalchemy import inspect, text

MIGRATION = "022_monitor_names.sql"
OLD_LAUNCH = (
    '{"container_name": "Pump", "mqtt_topics": ["telemetry/a/b"], '
    '"display_name": "Pump", "launch_version": 2}'
)


def test_monitor_names_and_saved_launches_are_renamed(disposable_database):
    migrations = migration_files()
    with disposable_database.begin() as connection:
        apply_migrations(
            connection, {k: v for k, v in migrations.items() if k < MIGRATION}
        )
        for statement in (
            "ALTER TABLE services RENAME COLUMN workload_id TO container_id",
            "ALTER TABLE services RENAME COLUMN service_name TO container_name",
            "ALTER TABLE services RENAME COLUMN topics TO mqtt_topic",
            "ALTER TABLE services RENAME CONSTRAINT services_workload_id_key "
            "TO services_container_id_key",
            "ALTER TABLE services RENAME CONSTRAINT services_service_name_key "
            "TO services_container_name_key",
        ):
            connection.execute(text(statement))
        connection.execute(
            text(
                "INSERT INTO services (id, container_id, container_name, mqtt_topic,"
                " operational_stage, operational_status, launch_config)"
                " VALUES ('s1', 'wl-1', 'Pump', '[\"telemetry/a/b\"]', 'running',"
                " '{}', CAST(:launch AS json))"
            ),
            {"launch": OLD_LAUNCH},
        )
        connection.execute(
            text(
                "INSERT INTO deployment_maintenance (id, revision, phase, monitors,"
                " updated_at) VALUES (1, 'r', 'preparing', CAST(:monitors AS jsonb),"
                " now())"
            ),
            {
                "monitors": '[{"previous_id": "s1", "config": '
                + OLD_LAUNCH
                + ', "previous_config": '
                + OLD_LAUNCH
                + '}, {"previous_id": "s2", "config": null}]'
            },
        )
    with disposable_database.begin() as connection:
        applied = apply_migrations(
            connection, {k: v for k, v in migrations.items() if k <= MIGRATION}
        )
        assert applied["applied"] == [MIGRATION]
        row = connection.execute(
            text(
                "SELECT workload_id, service_name, topics, launch_config"
                " FROM services WHERE id = 's1'"
            )
        ).one()
        monitors = connection.scalar(
            text("SELECT monitors FROM deployment_maintenance WHERE id = 1")
        )
    renamed = {
        "service_name": "Pump",
        "topics": ["telemetry/a/b"],
        "display_name": "Pump",
        "launch_version": 2,
    }
    assert tuple(row) == ("wl-1", "Pump", ["telemetry/a/b"], renamed)
    assert monitors == [
        {"previous_id": "s1", "config": renamed, "previous_config": renamed},
        {"previous_id": "s2", "config": None},
    ]
    constraints = {
        item["name"]
        for item in inspect(disposable_database).get_unique_constraints("services")
    }
    assert constraints == {"services_workload_id_key", "services_service_name_key"}
