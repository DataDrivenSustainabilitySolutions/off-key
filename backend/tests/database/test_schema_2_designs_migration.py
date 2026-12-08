"""Designs saved before schema 2 go with what was made from them; catalogues stay."""

from off_key_core.db.migrate import apply_migrations, migration_files
from off_key_core.db.models import (
    MonitoringPipeline,
    MonitoringService,
    PipelineRevision,
    PipelineRun,
)
from off_key_core.db.system import SystemConfiguration
from sqlalchemy import text
from sqlalchemy.orm import Session

MIGRATION = "009_schema_2_designs.sql"


def test_designs_and_monitors_are_removed_and_the_catalogue_kept(
    disposable_database,
):
    migrations = migration_files()
    catalogue = {"schema_version": 1, "brokers": [], "readings": []}
    with disposable_database.begin() as connection:
        apply_migrations(
            connection, {k: v for k, v in migrations.items() if k < MIGRATION}
        )
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS mqtt_topics ("
                "topic text PRIMARY KEY, "
                "service_id varchar(100) NOT NULL "
                "REFERENCES services(id) ON DELETE CASCADE)"
            )
        )
        session = Session(bind=connection)
        session.add_all(
            [
                SystemConfiguration(
                    id=1, revision=3, document=catalogue, updated_by="member"
                ),
                MonitoringPipeline(id="design", name="Design", draft={}),
                PipelineRevision(
                    id="revision",
                    pipeline_id="design",
                    number=1,
                    definition={"schema_version": 1},
                    fingerprint="f",
                    catalog_id="c",
                ),
                MonitoringService(
                    id="monitor", container_name="m", mqtt_topic=[], launch_config={}
                ),
            ]
        )
        session.flush()
        session.add(
            PipelineRun(
                id="run",
                service_id="monitor",
                revision_id="revision",
                execution={},
                launch_config={},
                layout={},
            )
        )
        session.flush()
    with disposable_database.begin() as connection:
        applied = apply_migrations(
            connection, {k: v for k, v in migrations.items() if k <= MIGRATION}
        )
        assert applied["applied"] == [MIGRATION]
    with disposable_database.connect() as connection:
        counts = {
            table: connection.scalar(text(f"SELECT count(*) FROM {table}"))
            for table in (
                "monitoring_pipelines",
                "monitoring_pipeline_revisions",
                "monitoring_pipeline_runs",
                "services",
            )
        }
        kept = connection.execute(
            text("SELECT revision, document FROM system_configuration")
        ).one()
    assert set(counts.values()) == {0}
    assert tuple(kept) == (3, catalogue)
