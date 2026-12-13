"""SQLAlchemy repositories for TACTIC data-service use cases."""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Literal

from off_key_core.db.alarm_notifications import record_alarms
from off_key_core.db.models import (
    Anomaly,
    MemberFavorite,
    MonitoringEvidence,
    Telemetry,
    User,
)
from off_key_core.schemas.alarms import (
    PROBABILITY_VALUE_TYPES,
    AlarmCursor,
)
from off_key_core.schemas.devices import MeasurementHistory
from off_key_core.schemas.user import normalize_email
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Text,
    and_,
    delete,
    distinct,
    false,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, array, insert
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from .anomaly_filters import AnomalyFilters

AlarmKey = tuple[str, datetime]


async def clear_deleted_alarms(session: AsyncSession, removed: list[AlarmKey]) -> None:
    """Clear the alarm flag on monitor results whose alarms were all deleted.

    Charts draw a monitor's alarm spans from its results, so a deleted alarm
    would otherwise stay red there. `removed` holds the deleted alarms'
    (monitor, time).
    """
    keys = sorted({key for key in removed if key[0]})
    if not keys:
        return
    services, times = (list(column) for column in zip(*keys, strict=True))
    deleted = select(
        func.unnest(literal(services, ARRAY(Text))).label("service_id"),
        func.unnest(literal(times, ARRAY(DateTime(timezone=True)))).label("timestamp"),
    ).subquery()
    remaining = (
        select(1)
        .where(
            Anomaly.service_id == MonitoringEvidence.service_id,
            Anomaly.timestamp == MonitoringEvidence.timestamp,
        )
        .exists()
    )
    await session.execute(
        update(MonitoringEvidence)
        .where(
            MonitoringEvidence.alarm.is_(True),
            MonitoringEvidence.service_id == deleted.c.service_id,
            MonitoringEvidence.timestamp == deleted.c.timestamp,
            ~remaining,
        )
        .values(alarm=False)
        .execution_options(synchronize_session=False)
    )


def touches_readings(column, reading_ids: Iterable[str]) -> ColumnElement[bool]:
    """Rows whose reading ids include at least one of these."""
    chosen = sorted(set(reading_ids))
    if not chosen:
        return false()
    return column.op("?|")(array(chosen, type_=Text))


def matching_anomalies(filters: AnomalyFilters) -> list[ColumnElement[bool]]:
    conditions = [
        touches_readings(Anomaly.reading_ids, scope)
        for scope in (filters.scope, filters.reading)
        if scope is not None
    ]
    if filters.service_id is not None:
        conditions.append(Anomaly.service_id == filters.service_id)
    if filters.since is not None:
        conditions.append(Anomaly.timestamp >= filters.since)
    if filters.until is not None:
        conditions.append(Anomaly.timestamp < filters.until)
    if filters.max_p_value is not None:
        conditions.append(Anomaly.value_type.in_(PROBABILITY_VALUE_TYPES))
        conditions.append(Anomaly.anomaly_value <= filters.max_p_value)
    return conditions


class TelemetryRepository:
    """Persistence operations for telemetry."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def history(
        self,
        *,
        reading_id: str,
        start: datetime,
        end: datetime,
        buckets: int,
        view: Literal["auto", "raw"],
        window_ms: int | None,
    ) -> MeasurementHistory:
        from .telemetry_history import read_history

        return await read_history(
            self._session,
            reading_id=reading_id,
            start=start,
            end=end,
            buckets=buckets,
            view=view,
            window_ms=window_ms,
        )

    async def list_data(
        self,
        *,
        reading_id: str,
        limit: int,
        after_timestamp: datetime | None,
        after_created: datetime | None,
        after_event_timestamp: datetime | None,
    ) -> list[
        tuple[datetime, float | bool | str | None, datetime | None, datetime | None]
    ]:
        query = select(
            Telemetry.timestamp,
            Telemetry.value,
            Telemetry.value_bool,
            Telemetry.value_text,
            Telemetry.created,
            func.coalesce(
                Telemetry.received_at, Telemetry.created, Telemetry.timestamp
            ).label("received_at"),
        ).where(
            Telemetry.reading_id == reading_id,
        )
        if after_timestamp is not None:
            query = query.where(Telemetry.timestamp < after_timestamp)
        if after_created is not None:
            if after_event_timestamp is None:
                raise ValueError(
                    "after_event_timestamp is required when after_created is provided"
                )
            query = query.where(
                or_(
                    Telemetry.created > after_created,
                    and_(
                        Telemetry.created == after_created,
                        Telemetry.timestamp > after_event_timestamp,
                    ),
                )
            ).order_by(Telemetry.created.asc(), Telemetry.timestamp.asc())
        else:
            query = query.order_by(Telemetry.timestamp.desc())

        query = query.limit(limit)
        result = await self._session.execute(query)
        rows: list[
            tuple[datetime, float | bool | str | None, datetime | None, datetime | None]
        ] = []
        for (
            timestamp,
            value,
            value_bool,
            value_text,
            created,
            received_at,
        ) in result.all():
            resolved: float | bool | str | None
            if value is not None:
                resolved = value
            elif value_bool is not None:
                resolved = value_bool
            else:
                resolved = value_text
            rows.append((timestamp, resolved, created, received_at))
        return rows

    async def first_timestamp(self, *, reading_id: str) -> datetime | None:
        return await self._session.scalar(
            select(func.min(Telemetry.timestamp)).where(
                Telemetry.reading_id == reading_id,
                or_(
                    Telemetry.value.is_not(None),
                    Telemetry.value_bool.is_not(None),
                    Telemetry.value_text.is_not(None),
                ),
            )
        )

    async def list_range(
        self,
        *,
        reading_id: str,
        start: datetime,
        end: datetime,
        buckets: int,
    ) -> list[tuple[datetime, float]]:
        """Return each time bucket's lowest and highest value, in time order.

        Buckets holding one or two rows return them all, so sparse ranges come
        back raw; dense ranges shrink to at most two points per bucket while
        spikes keep their real time and value.
        """
        width = max((end - start) / buckets, timedelta(microseconds=1))
        bucket = func.date_bin(width, Telemetry.timestamp, start)
        ranked = (
            select(
                Telemetry.timestamp,
                Telemetry.value,
                func.row_number()
                .over(
                    partition_by=bucket,
                    order_by=(Telemetry.value.asc(), Telemetry.timestamp.asc()),
                )
                .label("low"),
                func.row_number()
                .over(
                    partition_by=bucket,
                    order_by=(Telemetry.value.desc(), Telemetry.timestamp.asc()),
                )
                .label("high"),
            )
            .where(
                Telemetry.reading_id == reading_id,
                Telemetry.value.is_not(None),
                Telemetry.timestamp >= start,
                Telemetry.timestamp <= end,
            )
            .subquery()
        )
        query = (
            select(ranked.c.timestamp, ranked.c.value)
            .where(or_(ranked.c.low == 1, ranked.c.high == 1))
            .order_by(ranked.c.timestamp.asc())
        )
        result = await self._session.execute(query)
        return [(timestamp, value) for timestamp, value in result.all()]


class UserRepository:
    """Persistence operations for users."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def get_by_email(self, *, email: str) -> User | None:
        result = await self._session.execute(
            select(User).where(User.email == normalize_email(email))
        )
        return result.scalars().first()


class FavoriteRepository:
    """Persistence operations for member favorites."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def list(
        self, *, user_id: int, kind: str | None = None
    ) -> list[MemberFavorite]:
        query = select(MemberFavorite).where(MemberFavorite.user_id == user_id)
        if kind is not None:
            query = query.where(MemberFavorite.kind == kind)
        query = query.order_by(
            MemberFavorite.created_at, MemberFavorite.kind, MemberFavorite.item_id
        )
        return list((await self._session.scalars(query)).all())

    async def get(self, *, user_id: int, kind: str, item_id: str):
        return await self._session.get(MemberFavorite, (user_id, kind, item_id))

    async def count(self, *, user_id: int) -> int:
        count = await self._session.scalar(
            select(func.count())
            .select_from(MemberFavorite)
            .where(MemberFavorite.user_id == user_id)
        )
        return count or 0

    async def add(self, *, user_id: int, kind: str, item_id: str) -> None:
        # A concurrent add of the same favorite is not an error.
        await self._session.execute(
            insert(MemberFavorite)
            .values(user_id=user_id, kind=kind, item_id=item_id)
            .on_conflict_do_nothing()
        )

    async def remove(self, *, user_id: int, kind: str, item_id: str) -> None:
        await self._session.execute(
            delete(MemberFavorite).where(
                MemberFavorite.user_id == user_id,
                MemberFavorite.kind == kind,
                MemberFavorite.item_id == item_id,
            )
        )


class AnomalyRepository:
    """Persistence operations for anomalies."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def page(
        self,
        filters: AnomalyFilters,
        *,
        before: AlarmCursor | None,
        limit: int,
    ) -> list[Anomaly]:
        """Matching alarms, newest first, after a cursor."""
        query = (
            select(Anomaly)
            .where(*matching_anomalies(filters))
            .order_by(Anomaly.timestamp.desc(), Anomaly.alarm_id.desc())
            .limit(limit)
        )
        if before is not None:
            query = query.where(
                tuple_(Anomaly.timestamp, Anomaly.alarm_id)
                < tuple_(before.timestamp, before.alarm_id)
            )
        return list((await self._session.scalars(query)).all())

    async def summarize(
        self, filters: AnomalyFilters, owners: Mapping[str, str]
    ) -> tuple[int, int, datetime | None]:
        """Count, distinct owners and newest time of every matching alarm.

        `owners` names the device, or the broker, behind each reading; readings
        it lacks count toward no owner.
        """
        readings = _alarm_readings()
        owned = select(
            func.unnest(literal(list(owners), ARRAY(Text))).label("reading_id"),
            func.unnest(literal(list(owners.values()), ARRAY(Text))).label("owner"),
        ).subquery()
        distinct_owners = (
            select(func.count(distinct(owned.c.owner)))
            .select_from(Anomaly)
            .join(readings, true())
            .join(owned, owned.c.reading_id == readings.c.value)
            .where(*matching_anomalies(filters))
            .correlate(None)
            .scalar_subquery()
        )
        result = await self._session.execute(
            select(func.count(), distinct_owners, func.max(Anomaly.timestamp)).where(
                *matching_anomalies(filters)
            )
        )
        count, owner_count, latest = result.one()
        return count, owner_count, latest

    async def reading_counts(
        self, scope: frozenset[str] | None
    ) -> list[tuple[str, int]]:
        """Alarms per reading in a scope, multivariate rows once per reading."""
        readings = _alarm_readings()
        result = await self._session.execute(
            select(readings.c.value, func.count())
            .select_from(Anomaly)
            .join(readings, true())
            .where(*matching_anomalies(AnomalyFilters(scope=scope)))
            .group_by(readings.c.value)
        )
        return [(reading_id, count) for reading_id, count in result.all()]

    async def timeline(
        self, filters: AnomalyFilters, *, limit: int
    ) -> list[tuple[datetime, str, list[str]]]:
        """Matching alarms oldest first: when, by which monitor, about what."""
        result = await self._session.execute(
            select(Anomaly.timestamp, Anomaly.service_id, Anomaly.reading_ids)
            .where(*matching_anomalies(filters))
            .order_by(Anomaly.timestamp, Anomaly.service_id)
            .limit(limit)
        )
        return [
            (timestamp, monitor, list(reading_ids))
            for timestamp, monitor, reading_ids in result.all()
        ]

    async def count_since(self, *, since: datetime | None = None) -> int:
        query = select(func.count()).select_from(Anomaly)
        if since is not None:
            query = query.where(Anomaly.timestamp > since)
        result = await self._session.execute(query)
        return result.scalar_one()

    async def add(self, anomaly: Anomaly) -> bool:
        """Store an alarm and queue it for the alert recipients.

        False when an alarm of the same time and readings is already stored.
        """
        row = {
            column.name: getattr(anomaly, column.name)
            for column in Anomaly.__table__.columns
            if column.name != "readings_key"
        }
        return bool(await record_alarms(self._session, [row]))

    async def get(self, alarm_id: str) -> Anomaly | None:
        return await self._session.scalar(
            select(Anomaly).where(Anomaly.alarm_id == alarm_id)
        )

    async def delete(self, anomaly: Anomaly) -> None:
        await self._session.delete(anomaly)


def _alarm_readings():
    """Each reading id of an alarm row, one per row."""
    return func.jsonb_array_elements_text(Anomaly.reading_ids).table_valued("value")


class MonitoringEvidenceRepository:
    """Read-only persistence operations for static monitoring evidence."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def list_by_scope(
        self, *, scope: Iterable[str], limit: int
    ) -> list[MonitoringEvidence]:
        query = (
            select(MonitoringEvidence)
            .where(touches_readings(MonitoringEvidence.reading_ids, scope))
            .order_by(MonitoringEvidence.timestamp.desc())
            .limit(limit)
        )
        result = await self._session.execute(query)
        return list(result.scalars().all())

    async def list_chart(
        self,
        *,
        scope: Iterable[str],
        after_created: datetime | None,
        after_timestamp: datetime | None,
        after_service_id: str | None,
        after_sequence_number: int | None,
        limit: int,
        service_id: str | None = None,
        alarm: bool | None = None,
    ) -> list[
        Row[
            tuple[
                str,
                datetime,
                int,
                list[str],
                dict[str, str],
                str,
                str | None,
                float | None,
                float | None,
                list[dict[str, object]],
                list[dict[str, object]],
                list[dict[str, object]],
                list[dict[str, object]],
                float,
                bool,
                bool,
                datetime | None,
            ]
        ]
    ]:
        query = select(
            MonitoringEvidence.service_id,
            MonitoringEvidence.timestamp,
            MonitoringEvidence.sequence_number,
            MonitoringEvidence.reading_ids,
            MonitoringEvidence.input_timestamps,
            MonitoringEvidence.strategy,
            MonitoringEvidence.model_type,
            MonitoringEvidence.anomaly_score,
            MonitoringEvidence.restarted_martingale,
            MonitoringEvidence.tracker_results,
            MonitoringEvidence.detector_results,
            MonitoringEvidence.detector_inputs,
            MonitoringEvidence.forecasts,
            MonitoringEvidence.threshold,
            MonitoringEvidence.alarm,
            MonitoringEvidence.muted,
            MonitoringEvidence.created,
        ).where(touches_readings(MonitoringEvidence.reading_ids, scope))

        if service_id is not None:
            query = query.where(MonitoringEvidence.service_id == service_id)
        if alarm is not None:
            query = query.where(MonitoringEvidence.alarm.is_(alarm))

        if after_created is not None:
            if (
                after_timestamp is None
                or after_service_id is None
                or after_sequence_number is None
            ):
                raise ValueError(
                    "after_timestamp, after_service_id and after_sequence_number "
                    "are required when after_created is provided"
                )
            query = query.where(
                or_(
                    MonitoringEvidence.created > after_created,
                    and_(
                        MonitoringEvidence.created == after_created,
                        MonitoringEvidence.timestamp == after_timestamp,
                        MonitoringEvidence.service_id > after_service_id,
                    ),
                    and_(
                        MonitoringEvidence.created == after_created,
                        MonitoringEvidence.timestamp == after_timestamp,
                        MonitoringEvidence.service_id == after_service_id,
                        MonitoringEvidence.sequence_number > after_sequence_number,
                    ),
                    and_(
                        MonitoringEvidence.created == after_created,
                        MonitoringEvidence.timestamp > after_timestamp,
                    ),
                )
            ).order_by(
                MonitoringEvidence.created.asc(),
                MonitoringEvidence.timestamp.asc(),
                MonitoringEvidence.service_id.asc(),
                MonitoringEvidence.sequence_number.asc(),
            )
        else:
            query = query.order_by(
                MonitoringEvidence.created.desc(),
                MonitoringEvidence.timestamp.desc(),
                MonitoringEvidence.service_id.desc(),
                MonitoringEvidence.sequence_number.desc(),
            )

        result = await self._session.execute(query.limit(limit))
        rows = list(result.all())
        return rows if after_created is not None else list(reversed(rows))
