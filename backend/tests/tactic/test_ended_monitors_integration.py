"""Real database checks for listing ended monitors and erasing their data."""

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from off_key_core.db.migrate import apply_migrations
from off_key_core.db.models import (
    Anomaly,
    AnomalyIdentity,
    MemberFavorite,
    MonitoringEvidence,
    MonitoringService,
    User,
)
from off_key_core.db.pipelines import (
    MonitorEventRecord,
    MonitoringPipeline,
    PipelineActivation,
    PipelineRevision,
    PipelineRun,
    PipelineRunEvent,
)
from off_key_tactic_middleware.domain import ConflictError, NotFoundError
from off_key_tactic_middleware.services.orchestration.ended_monitors import (
    EndedMonitors,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

NOW = datetime.now(UTC)


def run(service_id, *, predecessor=None, ended=True, status="stopped", name=None):
    return PipelineRun(
        id=f"run-{service_id}",
        service_id=service_id,
        revision_id="revision",
        predecessor_run_id=predecessor and f"run-{predecessor}",
        execution={"inputs": [{"slot_id": "x", "reading_id": "temperature"}]},
        launch_config={
            "display_name": name,
            "monitoring": {"strategy": "adaptive_stream", "model_type": "hst"},
        },
        binding_metadata={"readings": [{"slot_id": "x", "reading_id": "temperature"}]},
        status=status,
        created_at=NOW - timedelta(hours=2),
        ended_at=NOW - timedelta(minutes=5) if ended else None,
    )


def evidence(service_id, sequence):
    return MonitoringEvidence(
        service_id=service_id,
        timestamp=NOW - timedelta(minutes=sequence),
        sequence_number=sequence,
        charger_id="busy",
        sensor_set=["temperature"],
        input_timestamps={},
        strategy="adaptive_stream",
        anomaly_score=4,
        threshold=3,
        alarm=True,
    )


def anomaly(service_id, minutes):
    return Anomaly(
        charger_id="busy",
        timestamp=NOW - timedelta(minutes=minutes),
        telemetry_type="temperature",
        service_id=service_id,
        anomaly_type="ml_adaptive_stream_univariate",
        anomaly_value=4,
    )


@pytest_asyncio.fixture
async def ended_db(disposable_database):
    with disposable_database.begin() as connection:
        apply_migrations(connection)
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions.begin() as session:
        session.add(MonitoringPipeline(id="pipeline", name="Design", draft={}))
        session.add(
            User(email="member@example.test", hashed_password="x", role="admin")
        )
        await session.flush()
        session.add(
            PipelineRevision(
                id="revision",
                pipeline_id="pipeline",
                number=1,
                definition={},
                fingerprint="f",
                catalog_id="c",
            )
        )
        await session.flush()
        # "first" was replaced by "replaced", which then ended: one monitor.
        session.add(run("first"))
        await session.flush()
        session.add(run("replaced", predecessor="first", name="Pump watch"))
        session.add(run("other"))
        session.add(run("cancelled", status="cancelled"))
        session.add(run("live", ended=False))
        await session.flush()
        # An update of "live" that failed before stopping it: no handoff.
        session.add(run("attempt", predecessor="live", status="failed"))
        session.add(
            MonitoringService(
                id="live", container_name="pipeline-live", mqtt_topic=["t"]
            )
        )
        await session.flush()
        session.add(
            PipelineRunEvent(run_id="run-replaced", source="tactic", kind="run_ended")
        )
        for service_id, handed_off in (("replaced", True), ("attempt", False)):
            session.add(
                PipelineActivation(
                    id=f"activation-{service_id}",
                    idempotency_key=service_id,
                    request_hash="hash",
                    revision_id="revision",
                    service_id=service_id,
                    run_id=f"run-{service_id}",
                    launch_config={},
                    claim_topics=[],
                    collection_fingerprint="fingerprint",
                    phase="succeeded" if handed_off else "failed",
                    retirement_started=handed_off,
                )
            )
        for service_id in ("first", "replaced", "other", "live"):
            session.add_all([evidence(service_id, 1), evidence(service_id, 2)])
            session.add(anomaly(service_id, 1))
            session.add(
                MonitorEventRecord(
                    service_id=service_id,
                    event="started",
                    author="member@example.test",
                    author_kind="member",
                )
            )
        user_id = await session.scalar(select(User.id))
        session.add(MemberFavorite(user_id=user_id, kind="monitor", item_id="replaced"))
    try:
        yield sessions
    finally:
        await engine.dispose()


async def count(session, model, **where):
    statement = select(func.count()).select_from(model)
    for column, value in where.items():
        statement = statement.where(getattr(model, column) == value)
    return await session.scalar(statement)


@pytest.mark.asyncio
async def test_ended_monitors_are_the_last_run_of_each_ended_chain(ended_db):
    async with ended_db() as session:
        listed = await EndedMonitors(session).recent()
    assert sorted(item["id"] for item in listed) == ["attempt", "other", "replaced"]
    replaced = next(item for item in listed if item["id"] == "replaced")
    assert replaced["display_name"] == "Pump watch"
    assert replaced["stream_ids"] == ["temperature"]
    assert replaced["status"] is False
    assert replaced["ended_at"]
    assert replaced["operational_status"] == {
        "stage": "stopped",
        "message_count": 0,
        "processed_message_count": 0,
        "is_stale": False,
    }
    assert replaced["origin"]["author"] == "member@example.test"


@pytest.mark.asyncio
async def test_erasing_removes_the_whole_chain_and_nothing_else(ended_db):
    async with ended_db() as session:
        ended = EndedMonitors(session)
        preview = await ended.data("replaced")
        assert (preview.alarms, preview.results, preview.runs) == (2, 4, 2)

        erased = await ended.erase("replaced")
        assert erased == preview
        for service_id in ("first", "replaced"):
            assert await count(session, MonitoringEvidence, service_id=service_id) == 0
            assert await count(session, Anomaly, service_id=service_id) == 0
            assert await count(session, MonitorEventRecord, service_id=service_id) == 0
            assert await count(session, PipelineRun, service_id=service_id) == 0
        assert await count(session, PipelineActivation) == 1
        assert await count(session, PipelineRunEvent) == 0
        assert await count(session, MemberFavorite) == 0
        assert await count(session, AnomalyIdentity) == 2
        for service_id in ("other", "live"):
            assert await count(session, MonitoringEvidence, service_id=service_id) == 2
            assert await count(session, Anomaly, service_id=service_id) == 1
        assert sorted(item["id"] for item in await ended.recent()) == [
            "attempt",
            "other",
        ]


@pytest.mark.asyncio
async def test_a_failed_update_never_reaches_the_monitor_it_tried_to_replace(
    ended_db,
):
    async with ended_db() as session:
        ended = EndedMonitors(session)
        assert (await ended.data("attempt")).runs == 1
        await ended.erase("attempt")
        assert await count(session, PipelineRun, service_id="live") == 1
        assert await count(session, MonitoringEvidence, service_id="live") == 2
        assert await count(session, Anomaly, service_id="live") == 1

        # Once the monitor itself stops, it ends on its own.
        await session.delete(await session.get(MonitoringService, "live"))
        live = await session.get(PipelineRun, "run-live")
        live.ended_at = NOW
        await session.commit()
        assert "live" in [item["id"] for item in await ended.recent()]


@pytest.mark.asyncio
async def test_a_failed_update_keeps_its_stopped_predecessor_listed(ended_db):
    async with ended_db() as session:
        await session.delete(await session.get(MonitoringService, "live"))
        live = await session.get(PipelineRun, "run-live")
        live.ended_at = NOW
        await session.commit()
        ended = EndedMonitors(session)
        listed = [item["id"] for item in await ended.recent()]
        assert {"attempt", "live"} <= set(listed)
        assert (await ended.data("attempt")).runs == 1
        assert (await ended.data("live")).runs == 1


@pytest.mark.asyncio
async def test_erasing_refuses_running_replaced_and_unknown_monitors(ended_db):
    async with ended_db() as session:
        ended = EndedMonitors(session)
        with pytest.raises(ConflictError, match="still runs"):
            await ended.erase("live")
        for service_id in ("first", "cancelled", "missing"):
            with pytest.raises(NotFoundError):
                await ended.data(service_id)
