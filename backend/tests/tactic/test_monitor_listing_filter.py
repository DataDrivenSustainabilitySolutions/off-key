"""Which monitors the listing counts as active, and their alarms, against real SQL."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_core.db.models import Anomaly, MonitoringService
from off_key_core.db.table_contracts import anomalies_table
from off_key_tactic_middleware.services.orchestration.radar_queries import (
    RadarServiceQueries,
)
from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import sessionmaker

NOW = datetime(2026, 11, 29, tzinfo=UTC)
# Each lifecycle as the stop and delete transitions leave the row.
LIFECYCLES = {
    "running": {"desired_state": "running"},
    "stopping": {"desired_state": "stopped", "stop_requested_at": NOW},
    "deleting": {"desired_state": "deleted", "stop_requested_at": NOW},
    "stopped": {"desired_state": "stopped"},
}


@pytest.fixture
def queries(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'monitors.db'}")
    MonitoringService.__table__.create(engine)
    # Without the hypertable DDL the ORM table runs on create.
    anomalies_table(MetaData()).create(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions.begin() as session:
        session.add_all(
            MonitoringService(
                id=name,
                container_name=f"monitor-{name}",
                mqtt_topic=[f"telemetry/{name}"],
                **values,
            )
            for name, values in LIFECYCLES.items()
        )
        now = datetime.now(UTC)
        session.add_all(
            Anomaly(
                alarm_id=f"{service_id}-{age}",
                timestamp=now - age,
                reading_ids=["power"],
                service_id=service_id,
                anomaly_type="conformal",
                anomaly_value=0.001,
            )
            for service_id, age in [
                ("running", timedelta(hours=1)),
                ("running", timedelta(hours=5)),
                ("running", timedelta(days=2)),
                ("stopped", timedelta(days=3)),
                ("stopped", timedelta(days=40)),
                ("deleting", timedelta(days=40)),
            ]
        )
    with sessions() as session:
        yield RadarServiceQueries(
            MagicMock(
                execute=AsyncMock(side_effect=session.execute),
                scalar=AsyncMock(return_value=None),
                scalars=AsyncMock(return_value=[]),
            ),
            workloads=None,
        )
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("active", "expected"),
    [
        (True, {"running"}),
        (False, {"stopping", "deleting", "stopped"}),
        (None, set(LIFECYCLES)),
    ],
)
async def test_only_monitors_meant_to_run_are_active(queries, active, expected):
    listed = await queries.list(active=active)
    assert {item["id"] for item in listed} == expected


@pytest.mark.asyncio
async def test_each_monitor_carries_its_alarms_of_the_last_day(queries):
    listed = {item["id"]: item for item in await queries.list()}
    assert listed["running"]["alarms_24h"] == 2
    assert listed["stopped"]["alarms_24h"] == 0
    assert listed["stopped"]["last_alarm_at"] is not None
    # Older than 30 days, an alarm no longer counts as the last one.
    assert listed["deleting"]["last_alarm_at"] is None
    assert (
        listed["stopping"] | {"alarms_24h": 0, "last_alarm_at": None}
        == (listed["stopping"])
    )


@pytest.mark.asyncio
async def test_a_monitor_shows_the_same_alarms_alone_as_in_the_list(queries):
    queries.workloads = MagicMock(
        get_status_and_labels=AsyncMock(return_value=(None, {}))
    )
    listed = {item["id"]: item for item in await queries.list()}
    detail = await queries.get("running")
    assert (detail["alarms_24h"], detail["last_alarm_at"]) == (
        listed["running"]["alarms_24h"],
        listed["running"]["last_alarm_at"],
    )
