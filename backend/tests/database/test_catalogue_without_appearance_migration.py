"""Saved catalogues lose entity icons, colours and topic appearances."""

import json

from off_key_core.db.migrate import apply_migrations, migration_files
from sqlalchemy import text

MIGRATION = "011_catalogue_without_appearance.sql"
ICON = {"icon": "pump", "color": "sage"}
DOCUMENT = {
    "format": "aberration-system",
    "label": "Plant",
    "connections": [{"id": "broker", "label": "Broker", "appearance": ICON}],
    "devices": [{"id": "pump", "label": "Pump", "appearance": ICON}],
    "streams": [{"id": "flow", "label": "Flow", "appearance": ICON}],
    "groups": [
        {"id": "line", "label": "Line", "color": "#397f74", "member_ids": ["pump"]}
    ],
    "topic_appearances": [
        {"broker_id": "broker", "topic": "plant", "appearance": ICON}
    ],
}
EXPECTED = {
    "format": "aberration-system",
    "label": "Plant",
    "connections": [{"id": "broker", "label": "Broker"}],
    "devices": [{"id": "pump", "label": "Pump"}],
    "streams": [{"id": "flow", "label": "Flow"}],
    "groups": [{"id": "line", "label": "Line", "member_ids": ["pump"]}],
}


def test_saved_catalogues_drop_icons_and_colours(disposable_database):
    migrations = migration_files()
    saved = json.dumps(DOCUMENT)
    with disposable_database.begin() as connection:
        apply_migrations(
            connection, {k: v for k, v in migrations.items() if k < MIGRATION}
        )
        connection.execute(
            text(
                "INSERT INTO system_configuration (id, revision, document, updated_by)"
                " VALUES (1, 1, CAST(:document AS jsonb), 'admin')"
            ),
            {"document": saved},
        )
        connection.execute(
            text(
                "INSERT INTO system_revisions (revision, document, updated_by)"
                " VALUES (1, CAST(:document AS jsonb), 'admin')"
            ),
            {"document": saved},
        )
        connection.execute(
            text(
                "INSERT INTO system_collection_configuration"
                " (id, revision, document, ingress_status, collection_status,"
                " updated_by) VALUES (1, 1, CAST(:document AS jsonb),"
                " '{}'::jsonb, '{}'::jsonb, 'admin')"
            ),
            {"document": json.dumps({"document": DOCUMENT, "bindings": {}})},
        )
    with disposable_database.begin() as connection:
        applied = apply_migrations(
            connection, {k: v for k, v in migrations.items() if k <= MIGRATION}
        )
        assert applied["applied"] == [MIGRATION]
        stored = [
            connection.execute(text(query)).scalar_one()
            for query in (
                "SELECT document FROM system_configuration",
                "SELECT document FROM system_revisions",
                "SELECT document -> 'document' FROM system_collection_configuration",
            )
        ]
    assert stored == [EXPECTED, EXPECTED, EXPECTED]
