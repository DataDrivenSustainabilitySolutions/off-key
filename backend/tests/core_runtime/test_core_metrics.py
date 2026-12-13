"""Core metrics: what a scrape shows, and when readiness stops answering ready."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aberration_core import roles as core_roles
from aberration_core.metrics import (
    CoreCollector,
    DatabaseProbe,
    DatabaseSample,
    MonitorSample,
    readiness_problems,
)
from aberration_core.roles import build_role_app, parse_roles
from fastapi.testclient import TestClient
from off_key_core.db.models import MonitoringService
from off_key_core.metrics import MetricsSettings
from off_key_domain.config.config import RadarWorkloadLifecycle
from prometheus_client import CollectorRegistry, generate_latest
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def scrape(collector) -> str:
    registry = CollectorRegistry()
    registry.register(collector)
    return generate_latest(registry).decode()


def running_collector(*, task_done=False, fatal=None):
    return SimpleNamespace(
        task=SimpleNamespace(done=lambda: task_done),
        writer=SimpleNamespace(
            fatal_error=fatal,
            total_records_written=40,
            total_records_rejected=1,
            total_batches_failed=0,
            queued_records=3,
            queue_capacity=1000,
            is_retrying=False,
            last_successful_write_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        buffer=SimpleNamespace(
            metrics=lambda: {"received": 50, "accepted": 41, "overload_dropped": 2}
        ),
        dropped=4,
        ownership=object(),
    )


def probe_with(failures: int, sample: DatabaseSample | None = None) -> DatabaseProbe:
    probe = DatabaseProbe(lambda: None)
    probe.failures = failures
    probe.sample = sample
    return probe


def app_state(**state):
    return SimpleNamespace(state=SimpleNamespace(ready=True, **state))


@pytest.mark.parametrize("raw", ["", " "])
def test_metrics_are_off_without_a_port(monkeypatch, raw):
    monkeypatch.setenv("METRICS_PORT", raw)
    assert MetricsSettings().METRICS_PORT is None


@pytest.mark.parametrize("raw", ["80", "70000", "metrics"])
def test_metrics_port_must_be_an_unprivileged_port(monkeypatch, raw):
    monkeypatch.setenv("METRICS_PORT", raw)
    with pytest.raises(ValueError):
        MetricsSettings()


def test_readiness_names_each_problem():
    assert readiness_problems(SimpleNamespace(state=SimpleNamespace())) == ["starting"]
    assert readiness_problems(app_state()) == []
    # One missed probe is a blip; two in a row mean the database is gone.
    assert readiness_problems(app_state(database_probe=probe_with(1))) == []
    assert readiness_problems(app_state(database_probe=probe_with(2))) == [
        "database_unreachable"
    ]
    assert readiness_problems(
        app_state(
            system_collector=running_collector(task_done=True, fatal=RuntimeError())
        )
    ) == ["collector_stopped", "telemetry_writer_failed"]


def test_ready_degrades_once_the_database_stops_answering(monkeypatch):
    probe = probe_with(0)

    @asynccontextmanager
    async def fake_probe(app):
        app.state.database_probe = probe
        yield

    @asynccontextmanager
    async def fake_control(app, config):
        yield

    monkeypatch.setattr(core_roles, "_probe_lifespan", fake_probe)
    monkeypatch.setattr(core_roles, "_control_lifespan", fake_control)
    monkeypatch.setattr(
        core_roles,
        "get_tactic_settings",
        lambda: SimpleNamespace(
            config=SimpleNamespace(
                radar_workload_lifecycle=RadarWorkloadLifecycle.PERSISTENT
            )
        ),
    )
    app = build_role_app(parse_roles("control"), bootstrap_schema_on_start=False)
    with TestClient(app) as client:
        assert client.get("/ready").status_code == 200
        probe.failures = 2
        answer = client.get("/ready")
        assert answer.status_code == 503
        assert answer.json()["problems"] == ["database_unreachable"]
        # Liveness is unaffected: restarting core would not bring the database back.
        assert client.get("/health").status_code == 200


def test_a_scrape_shows_collection_pool_database_and_monitors():
    sample = DatabaseSample(
        size_bytes=2048,
        connections=7,
        max_connections=100,
        archiving=True,
        archived_count=12,
        failed_count=1,
        last_archived_at=1_767_225_600.0,
        last_failed_at=None,
        monitors=(
            MonitorSample("m-1", "operational", 4.0, 0.0),
            MonitorSample("m-2", "operational", 5.0, 312.5),
            MonitorSample("m-3", "starting", None, None),
        ),
        taken_at=1_767_225_660.0,
        recently_failed_runs=2,
    )
    app = app_state(
        system_collector=running_collector(),
        database_probe=probe_with(0, sample),
    )
    pool = SimpleNamespace(size=lambda: 12, checkedout=lambda: 5)
    text = scrape(CoreCollector(app, pool=lambda: pool))

    for line in (
        "aberration_core_ready 1.0",
        "aberration_collection_received_total 50.0",
        "aberration_collection_accepted_total 41.0",
        "aberration_collection_invalid_total 0.0",
        "aberration_collection_overload_dropped_total 2.0",
        "aberration_collection_admission_dropped_total 4.0",
        "aberration_collection_written_total 40.0",
        "aberration_collection_writer_queue 3.0",
        "aberration_collection_owner 1.0",
        "aberration_collection_last_write_timestamp_seconds 1.7672256e+09",
        "aberration_database_pool_size 12.0",
        "aberration_database_pool_checked_out 5.0",
        "aberration_database_size_bytes 2048.0",
        "aberration_database_wal_archiving 1.0",
        "aberration_database_wal_archive_failures_total 1.0",
        "aberration_monitor_runs_failed_recently 2.0",
        'aberration_monitors{stage="operational"} 2.0',
        'aberration_monitors{stage="starting"} 1.0',
        'aberration_monitor_log_lag_seconds{monitor="m-2"} 312.5',
        'aberration_monitor_heartbeat_age_seconds{monitor="m-1"} 4.0',
    ):
        assert line in text, line
    # A monitor that has not reported yet has no lag or heartbeat series.
    assert 'monitor="m-3"' not in text


def test_core_without_collection_or_probe_still_scrapes():
    app = app_state()
    pool = SimpleNamespace(size=lambda: 5, checkedout=lambda: 0)
    text = scrape(CoreCollector(app, pool=lambda: pool))
    assert "aberration_database_pool_size 5.0" in text
    assert "aberration_collection_" not in text


@pytest.mark.asyncio
async def test_probe_counts_failures_in_a_row_and_keeps_the_last_sample():
    calls = []

    class Session:
        async def __aenter__(self):
            calls.append(1)
            raise ConnectionRefusedError

        async def __aexit__(self, *exc):
            return False

    probe = DatabaseProbe(Session, interval=0.01)
    previous = DatabaseSample(1, 1, 100, False, 0, 0, None, None, (), 1.0)
    probe.sample = previous
    await probe.refresh()
    await probe.refresh()
    assert probe.failures == 2
    assert not probe.reachable
    assert probe.sample is previous

    async def answer():
        return previous

    probe.probe_once = answer
    await probe.refresh()
    assert probe.failures == 0

    probe.start()
    await asyncio.sleep(0.05)
    await probe.stop()
    assert probe.attempts > 3


@pytest.mark.asyncio
async def test_a_database_that_stops_answering_fails_the_probe():
    stalled = asyncio.Event()

    async def never_answers():
        await stalled.wait()

    probe = DatabaseProbe(lambda: None, timeout=0.01)
    probe.probe_once = never_answers
    await probe.refresh()
    await probe.refresh()
    assert probe.failures == 2
    assert not probe.reachable


@pytest.mark.asyncio
async def test_probe_reads_a_real_database(disposable_database):
    MonitoringService.__table__.create(disposable_database)
    now = datetime.now(UTC)
    with disposable_database.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE monitoring_pipeline_runs "
                "(id text PRIMARY KEY, status text NOT NULL, ended_at timestamptz)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO monitoring_pipeline_runs VALUES "
                "('recent', 'failed', :recent), ('old', 'failed', :old), "
                "('stopped', 'stopped', :recent), ('running', 'running', NULL)"
            ),
            {"recent": now - timedelta(minutes=2), "old": now - timedelta(hours=2)},
        )
        connection.execute(
            insert(MonitoringService),
            [
                {
                    "id": "behind",
                    "container_name": "behind",
                    "mqtt_topic": [],
                    "desired_state": "running",
                    "operational_stage": "operational",
                    "operational_status": {"log_lag_seconds": 90.5},
                    "operational_updated_at": now,
                },
                {
                    "id": "new",
                    "container_name": "new",
                    "mqtt_topic": [],
                    "desired_state": "running",
                    "operational_stage": "starting",
                    "operational_status": {},
                    "operational_updated_at": None,
                },
                {
                    "id": "stopped",
                    "container_name": "stopped",
                    "mqtt_topic": [],
                    "desired_state": "stopped",
                    "operational_stage": "stopped",
                    "operational_status": {},
                    "operational_updated_at": None,
                },
            ],
        )
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    try:
        probe = DatabaseProbe(async_sessionmaker(engine))
        sample = await probe.probe_once()
    finally:
        await engine.dispose()
    assert sample.size_bytes > 0
    assert 0 < sample.connections <= sample.max_connections
    assert sample.failed_count >= 0
    assert sample.recently_failed_runs == 1
    assert [monitor.id for monitor in sample.monitors] == ["behind", "new"]
    behind, new = sample.monitors
    assert behind.log_lag_seconds == 90.5
    assert behind.heartbeat_age_seconds is not None
    assert behind.heartbeat_age_seconds < 60
    assert new.log_lag_seconds is None
    assert new.heartbeat_age_seconds is None


def test_alert_rules_use_only_metrics_that_core_and_the_pool_export():
    import re
    from pathlib import Path

    from off_key_mqtt_radar.pool.metrics import PoolCollector
    from prometheus_client import REGISTRY

    rules = (
        Path(__file__).resolve().parents[3] / "infra/stack/prometheus-alerts.yml"
    ).read_text()
    # The backup timers write aberration_backup_* (infra/scripts); the rest are ours.
    used = set(re.findall(r"\b(aberration_(?!backup_)[a-z_]+)", rules))
    sample = DatabaseSample(
        1, 1, 100, True, 1, 0, 1.0, 1.0, (MonitorSample("m", "failed", 1.0, 1.0),), 1.0
    )
    pool = SimpleNamespace(size=lambda: 1, checkedout=lambda: 0)
    core = CoreCollector(
        app_state(
            system_collector=running_collector(),
            database_probe=probe_with(0, sample),
        ),
        pool=lambda: pool,
    )
    replica = SimpleNamespace(
        children={},
        options=SimpleNamespace(kinds=("monitor",), capacity=1),
        healthy=True,
        last_renewed=0.0,
        crashes=0,
        memory_kills=0,
        lease_losses=0,
        gave_up=0,
    )
    exported = scrape(core) + scrape(PoolCollector(replica))  # type: ignore[arg-type]
    exported += generate_latest(REGISTRY).decode()
    missing = {name for name in used if f"\n{name}" not in "\n" + exported}
    assert not missing
