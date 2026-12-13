"""Store alarms together with the notification that tells people about them.

Monitors and members record alarms only through :func:`record_alarms`, so every
stored alarm is queued for the alert recipients in the same transaction: it is
neither stored without being queued nor queued twice.
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import MetaData

from .table_contracts import alarm_notifications_table, anomalies_table

# Bound to their own metadata, so RADAR records alarms without core's ORM models.
_metadata = MetaData()
ANOMALIES = anomalies_table(_metadata)
ALARM_NOTIFICATIONS = alarm_notifications_table(_metadata)


async def record_alarms(
    session: AsyncSession, rows: Sequence[dict[str, Any]]
) -> list[str]:
    """Store new alarms and queue each one for the alert recipients.

    An alarm the monitor already stored for the same time and readings is
    skipped and not queued again. Returns the ids of the alarms stored now. The
    caller commits.
    """
    if not rows:
        return []
    stored = (
        await session.execute(
            pg_insert(ANOMALIES)
            .values(list(rows))
            .on_conflict_do_nothing(
                index_elements=["service_id", "timestamp", "readings_key"]
            )
            .returning(ANOMALIES.c.alarm_id, ANOMALIES.c.timestamp)
        )
    ).all()
    if stored:
        await session.execute(
            insert(ALARM_NOTIFICATIONS).values(
                [
                    {"alarm_id": alarm_id, "timestamp": timestamp}
                    for alarm_id, timestamp in stored
                ]
            )
        )
    return [alarm_id for alarm_id, _ in stored]
