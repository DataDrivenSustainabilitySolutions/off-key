"""Use cases for alarms, by catalogue device and reading."""

from datetime import datetime
from uuid import uuid4

from off_key_core.config.logs import logger
from off_key_core.db.models import Anomaly
from off_key_core.schemas.alarms import (
    Alarm,
    AlarmCreate,
    AlarmCursor,
    AlarmPage,
    AlarmQuery,
    AlarmSummary,
    resolve_alarm_value_type,
)
from off_key_core.schemas.system import SystemSnapshot
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ...domain import (
    ConflictError,
    InfrastructureError,
    NotFoundError,
    ValidationError,
)
from ...repositories import AnomalyRepository
from ...repositories.anomaly_filters import AnomalyFilters
from ...repositories.data import clear_deleted_alarms
from .alarm_catalogue import AlarmCatalogue


class AlarmService:
    """Application-level alarm use cases."""

    def __init__(self, session: AsyncSession, repository: AnomalyRepository):
        self._session = session
        self._repository = repository

    async def list_alarms(
        self,
        catalogue: SystemSnapshot,
        *,
        device_id: str | None,
        stream_ids: list[str] | None,
        service_id: str | None,
        limit: int,
    ) -> list[Alarm]:
        """Newest alarms of a device, of readings, or of every reading."""
        if device_id is not None and stream_ids:
            raise ValidationError("Name either a device or readings")
        names = AlarmCatalogue(catalogue)
        scope = (
            names.device_scope(device_id)
            if device_id is not None
            else names.scope(stream_ids)[0]
            if stream_ids
            else None
        )
        if scope is not None and not scope:
            return []
        rows = await self._repository.page(
            AnomalyFilters(scope=scope, service_id=service_id), before=None, limit=limit
        )
        logger.debug(
            "event=tactic.alarms_read device_id=%s readings=%s count=%s",
            device_id,
            len(stream_ids or []),
            len(rows),
        )
        return [names.alarm(row) for row in rows]

    async def query(self, query: AlarmQuery, catalogue: SystemSnapshot) -> AlarmPage:
        """One page of alarms for catalogue readings, with catalogue names."""
        names = AlarmCatalogue(catalogue)
        filters, unknown = names.filters(query)
        scope = filters.scope
        if scope is not None and not scope:
            return AlarmPage(
                items=[],
                next=None,
                summary=AlarmSummary(count=0, devices=0, latest=None),
                readings=[],
                unknown_reading_ids=unknown,
            )
        rows = await self._repository.page(
            filters, before=query.before, limit=query.limit + 1
        )
        count, owners, latest = await self._repository.summarize(filters, names.owners)
        counted = (
            names.reading_count(reading_id, total)
            for reading_id, total in await self._repository.reading_counts(scope)
        )
        readings = sorted(
            (item for item in counted if item is not None),
            key=lambda item: (item.device_label or "", item.label, item.reading_id),
        )
        last = rows[query.limit - 1] if len(rows) > query.limit else None
        return AlarmPage(
            items=[names.alarm(row) for row in rows[: query.limit]],
            next=None
            if last is None
            else AlarmCursor(timestamp=last.timestamp, alarm_id=last.alarm_id),
            summary=AlarmSummary(count=count, devices=owners, latest=latest),
            readings=readings,
            unknown_reading_ids=unknown,
        )

    async def count_alarms(self, *, since: datetime | None = None) -> int:
        return await self._repository.count_since(since=since)

    async def create_alarm(
        self, payload: AlarmCreate, catalogue: SystemSnapshot
    ) -> Alarm:
        names = AlarmCatalogue(catalogue)
        anomaly = Anomaly(
            alarm_id=str(uuid4()),
            timestamp=payload.timestamp,
            service_id="",
            reading_ids=names.checked(payload.reading_ids),
            anomaly_type=payload.alarm_type,
            anomaly_value=payload.value,
            value_type=resolve_alarm_value_type(
                alarm_type=payload.alarm_type, value_type=payload.value_type
            ),
        )

        try:
            # Named before the commit expires the row's attributes.
            await self._repository.add(anomaly)
            alarm = names.alarm(anomaly)
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("Alarm already exists") from exc
        except Exception as exc:
            await self._session.rollback()
            raise InfrastructureError(f"Failed to create alarm: {exc}") from exc

        logger.warning(
            "event=tactic.alarm_created alarm_id=%s device_id=%s alarm_type=%s",
            alarm.alarm_id,
            alarm.device_id,
            alarm.alarm_type,
        )
        return alarm

    async def delete_alarm(self, *, alarm_id: str) -> None:
        anomaly = await self._repository.get(alarm_id)
        if anomaly is None:
            raise NotFoundError("Alarm not found")

        try:
            await self._repository.delete(anomaly)
            await self._session.flush()
            await clear_deleted_alarms(
                self._session,
                [(anomaly.service_id, anomaly.timestamp)],
            )
            await self._session.commit()
        except Exception as exc:
            await self._session.rollback()
            raise InfrastructureError(f"Failed to delete alarm: {exc}") from exc

        logger.info(
            "event=tactic.alarm_deleted alarm_id=%s timestamp=%s",
            alarm_id,
            anomaly.timestamp,
        )
