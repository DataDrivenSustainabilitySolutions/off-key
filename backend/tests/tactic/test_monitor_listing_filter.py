"""Which monitors the listing counts as active, against real SQL."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_core.db.models import MonitoringService
from off_key_tactic_middleware.services.orchestration.radar_queries import (
    RadarServiceQueries,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

NOW = datetime(2026, 11, 29, tzinfo=UTC)
# Each lifecycle as the stop and delete transitions leave the row.
LIFECYCLES = {
    "running": {"status": True, "desired_state": "running"},
    "stopping": {"status": True, "desired_state": "stopped", "stop_requested_at": NOW},
    "deleting": {"status": True, "desired_state": "deleted", "stop_requested_at": NOW},
    "stopped": {"status": False, "desired_state": "stopped"},
}


@pytest.fixture
def queries(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'monitors.db'}")
    MonitoringService.__table__.create(engine)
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
