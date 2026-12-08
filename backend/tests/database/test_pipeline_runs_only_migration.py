"""Monitors from before pipelines are removed; pipeline monitors and catalogues stay."""

from off_key_core.db.migrate import apply_migrations, migration_files
from off_key_core.db.models import (
    MonitoringPipeline,
    MonitoringService,
    PipelineRevision,
    PipelineRun,
)
from sqlalchemy import text
from sqlalchemy.orm import Session

MIGRATION = "008_pipeline_runs_only.sql"


def test_monitors_without_a_pipeline_run_are_removed(disposable_database):
    migrations = migration_files()
    with disposable_database.begin() as connection:
        apply_migrations(
            connection, {k: v for k, v in migrations.items() if k < MIGRATION}
        )
    with disposable_database.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS mqtt_topics ("
                "topic text PRIMARY KEY, "
                "service_id varchar(100) NOT NULL "
                "REFERENCES services(id) ON DELETE CASCADE)"
            )
        )
        connection.execute(
            text(
                "ALTER TABLE monitoring_pipeline_runs "
                "ALTER COLUMN execution DROP NOT NULL, "
                "ALTER COLUMN revision_id DROP NOT NULL"
            )
        )
        session = Session(bind=connection)
        session.add_all(
            [
                MonitoringPipeline(id="design", name="Design", draft={}),
                PipelineRevision(
                    id="revision",
                    pipeline_id="design",
                    number=1,
                    definition={},
                    fingerprint="f",
                    catalog_id="c",
                ),
                *(
                    MonitoringService(
                        id=name, container_name=name, mqtt_topic=[], launch_config={}
                    )
                    for name in ("pipeline", "form", "bare")
                ),
                PipelineRun(
                    id="form-run", service_id="form", launch_config={}, layout={}
                ),
            ]
        )
        session.flush()
        session.add(
            PipelineRun(
                id="pipeline-run",
                service_id="pipeline",
                revision_id="revision",
                predecessor_run_id="form-run",
                execution={},
                launch_config={},
                layout={},
            )
        )
        session.flush()
    with disposable_database.begin() as connection:
        applied = apply_migrations(
            connection, {k: v for k, v in migrations.items() if k <= MIGRATION}
        )["applied"]
    assert applied == [MIGRATION]
    with disposable_database.connect() as connection:
        services = connection.scalars(text("SELECT id FROM services")).all()
        runs = connection.execute(
            text("SELECT id, predecessor_run_id FROM monitoring_pipeline_runs")
        ).all()
    assert services == ["pipeline"]
    assert runs == [("pipeline-run", None)]
