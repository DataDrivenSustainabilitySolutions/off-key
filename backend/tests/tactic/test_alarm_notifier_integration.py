"""Alarms that monitors raise and members record reach the alert recipients."""

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from off_key_core.db.alarm_notifications import record_alarms
from off_key_core.db.migrate import apply_migrations
from off_key_core.db.models import AlarmNotification, Anomaly
from off_key_core.db.system import SystemConfiguration
from off_key_core.schemas.alarms import AlarmCreate
from off_key_core.schemas.system import SystemDocument, SystemSnapshot
from off_key_core.utils.mail import alarm_email
from off_key_domain.errors import ConflictError
from off_key_domain.repositories import AnomalyRepository
from off_key_domain.services.data.alarm_notifier import LISTED, AlarmNotifier
from off_key_domain.services.data.alarms import AlarmService
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.env import EMAIL_ENVIRONMENT, set_environment

DOCUMENT = SystemDocument(
    connections=[{"id": "broker", "label": "Plant MQTT", "host": "broker"}],
    devices=[{"id": "pump", "label": "Pump 1", "connection_id": "broker"}],
    streams=[
        {
            "id": "flow",
            "label": "Flow",
            "connection_id": "broker",
            "device_id": "pump",
            "topic": "pump/flow",
        }
    ],
)
AT = datetime(2026, 12, 13, 12, tzinfo=UTC)


def raised(seconds: int, **fields) -> dict:
    """An alarm row as a monitor writes it."""
    return {
        "timestamp": AT + timedelta(seconds=seconds),
        "service_id": "monitor",
        "reading_ids": ["flow"],
        "anomaly_type": "ml_conformal_static_univariate",
        "anomaly_value": 0.001,
        "value_type": "conformal_pvalue",
        **fields,
    }


@pytest_asyncio.fixture
async def sessions(disposable_database, monkeypatch):
    set_environment(monkeypatch, EMAIL_ENVIRONMENT)
    monkeypatch.setenv("ANOMALY_ALERT_RECIPIENTS", "oncall@example.com")
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://aberration.example")
    with disposable_database.begin() as connection:
        apply_migrations(connection)
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory.begin() as session:
        session.add(
            SystemConfiguration(
                id=1,
                revision=1,
                document=DOCUMENT.model_dump(mode="json"),
                updated_by="integration",
            )
        )
    try:
        yield factory
    finally:
        await engine.dispose()


class Outbox:
    """Records each email instead of sending it, or fails like a broken SMTP."""

    def __init__(self, *, failing: bool = False):
        self.failing = failing
        self.sent: list[tuple[list, int]] = []

    async def __call__(self, alarms, total):
        if self.failing:
            raise ConnectionError("smtp down")
        self.sent.append((alarms, total))


async def queued(sessions) -> list[str]:
    async with sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AlarmNotification.alarm_id).order_by(
                        AlarmNotification.timestamp
                    )
                )
            ).all()
        )


@pytest.mark.asyncio
async def test_a_monitors_alarms_are_emailed_once_by_catalogue_name(sessions):
    async with sessions() as session:
        stored = await record_alarms(session, [raised(1), raised(0)])
        # The monitor retries the same batch: nothing is stored or queued twice.
        assert await record_alarms(session, [raised(1)]) == []
        await session.commit()
    assert len(stored) == 2
    assert sorted(await queued(sessions)) == sorted(stored)

    outbox = Outbox()
    assert await AlarmNotifier(sessions=sessions, send=outbox).notify() == 2

    [(alarms, total)] = outbox.sent
    assert total == 2
    assert [alarm.timestamp for alarm in alarms] == [AT, AT + timedelta(seconds=1)]
    assert {(alarm.device_label, alarm.monitor_id) for alarm in alarms} == {
        ("Pump 1", "monitor")
    }
    assert await queued(sessions) == []
    # Nothing new: no second email.
    assert await AlarmNotifier(sessions=sessions, send=outbox).notify() == 0
    assert len(outbox.sent) == 1


@pytest.mark.asyncio
async def test_an_alarm_recorded_by_hand_is_queued_like_a_monitors(sessions):
    payload = AlarmCreate(
        reading_ids=["flow"], timestamp=AT, alarm_type="spike", value=3.0
    )
    snapshot = SystemSnapshot(revision=1, storage_origin="saved", document=DOCUMENT)
    async with sessions() as session:
        alarm = await AlarmService(session, AnomalyRepository(session)).create_alarm(
            payload, snapshot
        )
    async with sessions() as session:
        with pytest.raises(ConflictError):
            await AlarmService(session, AnomalyRepository(session)).create_alarm(
                payload, snapshot
            )
    assert await queued(sessions) == [alarm.alarm_id]

    outbox = Outbox()
    await AlarmNotifier(sessions=sessions, send=outbox).notify()
    [(alarms, _)] = outbox.sent
    assert [(item.alarm_id, item.monitor_id) for item in alarms] == [
        (alarm.alarm_id, None)
    ]


@pytest.mark.asyncio
async def test_a_failed_email_keeps_the_alarms_and_tries_again_later(sessions):
    async with sessions() as session:
        [alarm_id] = await record_alarms(session, [raised(0)])
        await session.commit()

    assert (
        await AlarmNotifier(sessions=sessions, send=Outbox(failing=True)).notify() == 0
    )
    async with sessions() as session:
        notification = await session.get(AlarmNotification, alarm_id)
        assert notification is not None
        assert notification.attempts == 1
        assert notification.due_at > await session.scalar(select(func.now()))

    outbox = Outbox()
    # Not due yet.
    assert await AlarmNotifier(sessions=sessions, send=outbox).notify() == 0
    async with sessions() as session:
        await session.execute(update(AlarmNotification).values(due_at=func.now()))
        await session.commit()
    assert await AlarmNotifier(sessions=sessions, send=outbox).notify() == 1
    assert await queued(sessions) == []


@pytest.mark.asyncio
async def test_one_email_names_the_first_alarms_and_counts_the_rest(sessions):
    async with sessions() as session:
        await record_alarms(session, [raised(n) for n in range(LISTED + 5)])
        await session.commit()

    outbox = Outbox()
    await AlarmNotifier(sessions=sessions, send=outbox).notify()

    [(alarms, total)] = outbox.sent
    assert (len(alarms), total) == (LISTED, LISTED + 5)
    subject, body = alarm_email(alarms, total)
    assert subject == f"{LISTED + 5} new alarms on Pump 1"
    assert "And 5 more." in body
    assert f"https://aberration.example/anomalies/{alarms[0].alarm_id}" in body
    assert "Pump 1, Flow" in body


@pytest.mark.asyncio
async def test_deleted_or_long_unsent_alarms_leave_the_queue_unsent(sessions):
    async with sessions() as session:
        deleted, stale = await record_alarms(session, [raised(0), raised(1)])
        await session.execute(delete(Anomaly).where(Anomaly.alarm_id == deleted))
        await session.execute(
            update(AlarmNotification)
            .where(AlarmNotification.alarm_id == stale)
            .values(queued_at=func.now() - timedelta(days=2))
        )
        await session.commit()

    outbox = Outbox()
    assert await AlarmNotifier(sessions=sessions, send=outbox).notify() == 0
    assert outbox.sent == []
    assert await queued(sessions) == []


@pytest.mark.asyncio
async def test_a_disabled_notifier_drops_alarms_without_email(sessions):
    async with sessions() as session:
        await record_alarms(session, [raised(0)])
        await session.commit()

    outbox = Outbox()
    notifier = AlarmNotifier(enabled=False, sessions=sessions, send=outbox)
    assert await notifier.notify() == 0
    assert outbox.sent == []
    assert await queued(sessions) == []
