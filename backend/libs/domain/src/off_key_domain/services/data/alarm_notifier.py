"""Email the alert recipients about the alarms monitors and members record.

Every stored alarm is queued in ``alarm_notifications`` by the transaction that
stores it. Once a minute the notifier claims what is due, names it from the
catalogue and sends one email for all of it. A failed email leaves the alarms
queued and tries again later, waiting longer each time; alarms that could not be
sent for a day are dropped, so a broken mail setup cannot grow the queue
without bound. Delivery is at least once: a crash after sending and before
removing the claimed rows sends them again.
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime

from off_key_core.config.logs import logger
from off_key_core.db.base import get_async_session_local
from off_key_core.db.models import AlarmNotification, Anomaly
from off_key_core.schemas.alarms import Alarm
from off_key_core.utils.mail import send_alarms_email
from sqlalchemy import CursorResult, delete, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..catalogue.system import SystemService
from .alarm_catalogue import AlarmCatalogue

INTERVAL_SECONDS = 60
# Alarms one email covers, and how many of them it names one by one.
BATCH = 1000
LISTED = 20
# A claimed alarm is due again after this many seconds, doubled per attempt.
RETRY_SECONDS = 60
MAX_RETRY_SECONDS = 3600
GIVE_UP = "1 day"

_EXPIRE = text(f"""
    DELETE FROM alarm_notifications
    WHERE queued_at < now() - interval '{GIVE_UP}'
""")
_CLAIM = text("""
    UPDATE alarm_notifications
    SET attempts = attempts + 1,
        due_at = now()
            + least(:retry * power(2, attempts), :max_retry) * interval '1 second'
    WHERE alarm_id IN (
        SELECT alarm_id FROM alarm_notifications
        WHERE due_at <= now()
        ORDER BY queued_at
        LIMIT :batch
        FOR UPDATE SKIP LOCKED
    )
    RETURNING alarm_id, timestamp
""")

SendAlarms = Callable[[list[Alarm], int], Awaitable[None]]


class AlarmNotifier:
    """Send queued alarms to the alert recipients, one email per pass.

    With ``enabled`` off, as on the public demo, queued alarms are dropped
    without an email.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        interval_seconds: float = INTERVAL_SECONDS,
        sessions: async_sessionmaker[AsyncSession] | None = None,
        send: SendAlarms = send_alarms_email,
    ) -> None:
        self.enabled = enabled
        self.interval_seconds = interval_seconds
        self._sessions = sessions
        self._send = send
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.notify()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("event=alarm_notifier.pass_failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), self.interval_seconds)
            except TimeoutError:
                continue

    def _session(self) -> AsyncSession:
        return (self._sessions or get_async_session_local())()

    async def notify(self) -> int:
        """Send what is due in one email; returns how many alarms it named."""
        async with self._session() as session:
            expired = await session.execute(_EXPIRE)
            claimed: list[tuple[str, datetime]] = [
                (alarm_id, timestamp)
                for alarm_id, timestamp in await session.execute(
                    _CLAIM,
                    {
                        "retry": RETRY_SECONDS,
                        "max_retry": MAX_RETRY_SECONDS,
                        "batch": BATCH,
                    },
                )
            ]
            await session.commit()
        dropped = expired.rowcount if isinstance(expired, CursorResult) else 0
        if dropped:
            logger.error(
                "event=alarm_notifier.gave_up alarm_count=%s after=%s",
                dropped,
                GIVE_UP,
            )
        if not claimed:
            return 0
        if not self.enabled:
            await self._remove(claimed)
            logger.info(
                "event=alarm_notifier.skipped alarm_count=%s reason=disabled",
                len(claimed),
            )
            return 0

        alarms = await self._named(claimed)
        if alarms:
            try:
                await self._send(alarms[:LISTED], len(alarms))
            except Exception as error:
                # They stay queued and are claimed again once due.
                logger.error(
                    "event=alarm_notifier.send_failed alarm_count=%s error=%s",
                    len(alarms),
                    error,
                )
                return 0
        # Alarms deleted since they were queued are dropped with the rest.
        await self._remove(claimed)
        return len(alarms)

    async def _named(self, claimed: list[tuple[str, datetime]]) -> list[Alarm]:
        async with self._session() as session:
            rows = (
                await session.scalars(
                    select(Anomaly).where(
                        tuple_(Anomaly.alarm_id, Anomaly.timestamp).in_(claimed)
                    )
                )
            ).all()
            names = AlarmCatalogue(await SystemService(session).read())
        return sorted(
            (names.alarm(row) for row in rows),
            key=lambda alarm: (alarm.timestamp, alarm.alarm_id),
        )

    async def _remove(self, claimed: list[tuple[str, datetime]]) -> None:
        async with self._session() as session:
            await session.execute(
                delete(AlarmNotification).where(
                    AlarmNotification.alarm_id.in_(
                        [alarm_id for alarm_id, _ in claimed]
                    )
                )
            )
            await session.commit()
