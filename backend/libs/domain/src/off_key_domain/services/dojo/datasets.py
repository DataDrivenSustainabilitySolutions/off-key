"""Create, read and delete Dojo datasets.

Points are copied in batches with PostgreSQL COPY inside one transaction, so a
rejected upload leaves nothing behind. Writes respect release maintenance but
do not take the collection lock: a long import must not block catalogue edits.
"""

import builtins
import csv
import heapq
import io
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from asyncpg.exceptions import UniqueViolationError
from off_key_core.config.logs import log_security_event
from off_key_core.db.collection_runtime import read_collection_runtime
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Agent,
    DojoDataset,
    DojoLabel,
    DojoPoint,
    DojoRun,
    DojoRunResult,
    DojoSeries,
    DojoSuite,
    DojoSuiteDataset,
    Telemetry,
    User,
)
from off_key_core.models.dataset_profile import profile_dataset, profile_series
from off_key_core.schemas.dojo import (
    MAX_DATASET_LABELS,
    MAX_DATASET_POINTS,
    MAX_DATASET_SERIES,
    CsvImportQuery,
    DatasetChange,
    DatasetFromHistory,
    DatasetListPage,
    DatasetListQuery,
    DatasetOrigin,
    DatasetPoint,
    DatasetPointsPage,
    DatasetPointsQuery,
    DatasetProfile,
    DatasetSeriesView,
    DatasetSummary,
    DatasetView,
    DatasetWithFaults,
    SeriesProfile,
)
from sqlalchemy import Text, delete, func, insert, literal, select, update
from sqlalchemy.exc import IntegrityError

from ...errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from .csv_import import LabelRuns, read_points
from .faults import kept, plan_faults, written_value
from .labels import (
    all_labels_hidden,
    dataset_hides_labels,
    dataset_labels,
    dataset_row,
    dataset_series,
    injected,
    labels_hidden,
)
from .owners import made_by, require_no_evidence

COPY_BATCH = 20_000
EXPORT_BATCH = 20_000
EXPORT_CHUNK_ROWS = 1_000
# Values a series profile reads, from the start of the series.
PROFILE_POINTS = 200_000
# Values a whole dataset's profile reads, shared among its series.
DATASET_PROFILE_POINTS = 1_000_000
POINT_COLUMNS = ("series_id", "timestamp", "value")
HISTORY_POINT_COLUMNS = ("series_id", "timestamp", "value", "log_seq", "received_at")
# A label needs an end after its start; one marked value gets this much.
SINGLE_VALUE = timedelta(milliseconds=1)


@dataclass
class _Series:
    id: str
    position: int
    name: str
    unit: str | None = None
    reading_id: str | None = None
    point_count: int = 0
    start_at: datetime | None = None
    end_at: datetime | None = None
    stored: bool = False

    def add(self, timestamp: datetime) -> None:
        self.point_count += 1
        if self.start_at is None or timestamp < self.start_at:
            self.start_at = timestamp
        if self.end_at is None or timestamp > self.end_at:
            self.end_at = timestamp


def _too_many_points() -> ValidationError:
    return ValidationError(
        f"A dataset holds at most {MAX_DATASET_POINTS:,} points; "
        "use a shorter window or fewer series"
    )


def _too_many_series() -> ValidationError:
    return ValidationError(f"A dataset holds at most {MAX_DATASET_SERIES} series")


def _require_hide_labels_allowed(
    hide_labels: bool, created_by_agent: Agent | None
) -> None:
    if created_by_agent is not None and hide_labels:
        raise ForbiddenError(
            "Only a member may hide a dataset's labels from agent keys"
        )


def _label_column_name(series_names: Sequence[str]) -> str:
    used = set(series_names)
    return next(
        (
            candidate
            for candidate in ("label", "anomaly", "_label")
            if candidate not in used
        ),
        f"label_{len(series_names)}",
    )


class _SeriesCursor:
    """Pages one series' points in timestamp order for wide CSV export."""

    def __init__(self, session, series_id: str):
        self.session = session
        self.series_id = series_id
        self.page: list[tuple[datetime, float]] = []
        self.offset = 0
        self.after: datetime | None = None
        self.exhausted = False

    async def next_point(self) -> tuple[datetime, float] | None:
        if self.offset >= len(self.page) and (
            self.exhausted or not await self._refill()
        ):
            return None
        point = self.page[self.offset]
        self.offset += 1
        return point

    async def _refill(self) -> bool:
        stmt = select(DojoPoint.timestamp, DojoPoint.value).where(
            DojoPoint.series_id == self.series_id
        )
        if self.after is not None:
            stmt = stmt.where(DojoPoint.timestamp > self.after)
        rows = (
            await self.session.execute(
                stmt.order_by(DojoPoint.timestamp).limit(EXPORT_BATCH)
            )
        ).all()
        if not rows:
            self.exhausted = True
            return False
        self.page = [(ts, val) for ts, val in rows]
        self.offset = 0
        self.after = rows[-1][0]
        if len(rows) < EXPORT_BATCH:
            self.exhausted = True
        return True


def _unique_names(labels: Iterable[str]) -> list[str]:
    labels = list(labels)
    reserved = set(labels)
    used: set[str] = set()
    suffixes: dict[str, int] = {}
    names = []
    for label in labels:
        name = label
        if name in used:
            suffix = suffixes.get(label, 2)
            while f"{label} ({suffix})" in reserved or f"{label} ({suffix})" in used:
                suffix += 1
            name = f"{label} ({suffix})"
            suffixes[label] = suffix + 1
        used.add(name)
        names.append(name)
    return names


class DojoDatasets:
    def __init__(self, session):
        self.session = session

    async def list(
        self, query: DatasetListQuery, caller: User | Agent | None = None
    ) -> DatasetListPage:
        series_count = (
            select(func.count())
            .where(DojoSeries.dataset_id == DojoDataset.id)
            .correlate(DojoDataset)
            .scalar_subquery()
        )
        statement = select(DojoDataset, series_count)
        if query.mine and caller is not None:
            statement = statement.where(
                made_by(caller, DojoDataset.created_by, DojoDataset.created_by_agent_id)
            )
        rows = (
            await self.session.execute(
                statement.order_by(DojoDataset.created_at.desc(), DojoDataset.id)
                .offset(query.offset)
                .limit(query.limit + 1)
            )
        ).all()
        items = [self._summary(row, count) for row, count in rows[: query.limit]]
        more = len(rows) > query.limit
        return DatasetListPage(
            items=items, next_offset=query.offset + query.limit if more else None
        )

    async def get(
        self, dataset_id: str, caller: User | Agent | None = None
    ) -> DatasetView:
        row = await dataset_row(self.session, dataset_id)
        series = await dataset_series(self.session, row.id)
        source = row.source
        if labels_hidden(row, caller):
            source = {key: value for key, value in source.items() if key != "faults"}
        return DatasetView(
            **self._summary(row, len(series)).model_dump(),
            source=source,
            series=[
                DatasetSeriesView.model_validate(
                    {key: getattr(item, key) for key in DatasetSeriesView.model_fields}
                )
                for item in series
            ],
        )

    async def change(self, dataset_id: str, change: DatasetChange) -> DatasetView:
        await require_application_writes(self.session)
        row = await dataset_row(self.session, dataset_id, lock=True)
        if change.name is not None:
            row.name = self._name(change.name)
        if change.description is not None:
            row.description = change.description
        if change.labels_hidden is not None:
            source = dict(row.source or {})
            if change.labels_hidden:
                source["labels_hidden"] = True
            else:
                source.pop("labels_hidden", None)
            row.source = source
        await self.session.commit()
        return await self.get(dataset_id)

    async def remove(self, dataset_id: str, caller: User | Agent | None = None) -> None:
        """Delete a dataset with its runs. A key deletes only a dataset it made,
        holding only runs it queued, none of them a proposal's or monitor's test.
        """
        await require_application_writes(self.session)
        row = await dataset_row(self.session, dataset_id, lock=True)
        agent = caller if isinstance(caller, Agent) else None
        if agent is not None:
            await self._require_agent_may_delete(row, agent)
        runs = select(DojoRun.id).where(DojoRun.dataset_id == row.id)
        active = await self.session.scalar(
            select(func.count()).where(
                DojoRun.dataset_id == row.id,
                DojoRun.status.in_(("queued", "running")),
            )
        )
        if active:
            raise ConflictError("Cancel the dataset's runs before deleting it")
        suites = (
            await self.session.scalars(
                select(DojoSuite.name)
                .join(DojoSuiteDataset, DojoSuiteDataset.suite_id == DojoSuite.id)
                .where(DojoSuiteDataset.dataset_id == row.id)
                .order_by(DojoSuite.name)
            )
        ).all()
        if suites:
            # A suite's datasets never change, so its studies stay comparable.
            raise ConflictError(
                "The dataset belongs to the suite "
                f"{', '.join(map(repr, suites[:3]))}; delete the suite first"
            )
        # Points and results carry no foreign key, so they go first; the
        # runs themselves cascade with the dataset.
        await self.session.execute(
            delete(DojoRunResult).where(DojoRunResult.run_id.in_(runs))
        )
        await self.session.execute(
            delete(DojoPoint).where(
                DojoPoint.series_id.in_(
                    select(DojoSeries.id).where(DojoSeries.dataset_id == row.id)
                )
            )
        )
        await self.session.delete(row)
        await self.session.commit()
        if agent is not None:
            log_security_event(
                "dojo_dataset_deleted_by_agent", agent.name, {"dataset_id": dataset_id}
            )

    async def _require_agent_may_delete(self, row: DojoDataset, agent: Agent) -> None:
        if row.created_by_agent_id != agent.id:
            raise ForbiddenError("A key deletes only the datasets it made")
        run_ids = list(
            await self.session.scalars(
                select(DojoRun.id).where(DojoRun.dataset_id == row.id)
            )
        )
        others = await self.session.scalar(
            select(func.count()).where(
                DojoRun.dataset_id == row.id,
                DojoRun.created_by_agent_id.is_distinct_from(agent.id),
            )
        )
        if others:
            raise ForbiddenError(
                "The dataset holds runs that a member or another key queued, "
                "so a key cannot delete it"
            )
        await require_no_evidence(self.session, run_ids)

    async def points(
        self, dataset_id: str, series_id: str, query: DatasetPointsQuery
    ) -> DatasetPointsPage:
        series = await self.session.get(DojoSeries, series_id)
        if series is None or series.dataset_id != dataset_id:
            raise NotFoundError("Series not found")
        statement = select(DojoPoint.timestamp, DojoPoint.value).where(
            DojoPoint.series_id == series_id
        )
        if query.after is not None:
            statement = statement.where(DojoPoint.timestamp > query.after)
        rows = (
            await self.session.execute(
                statement.order_by(DojoPoint.timestamp).limit(query.limit + 1)
            )
        ).all()
        items = [
            DatasetPoint(timestamp=timestamp, value=value)
            for timestamp, value in rows[: query.limit]
        ]
        return DatasetPointsPage(
            items=items,
            next_after=items[-1].timestamp if len(rows) > query.limit else None,
        )

    async def export_csv(
        self,
        dataset_id: str,
        *,
        include_labels: bool = False,
        caller: User | Agent | None = None,
    ) -> tuple[str, AsyncIterator[str]]:
        """Stream a dataset as wide CSV (timestamp, then one column per series).

        Validates existence and label visibility before streaming begins, so
        404 and 403 errors answer normally. The output feeds both
        ``POST /v1/dojo/datasets/csv`` and ``python -m off_key_radar.dojo.local``.
        """
        dataset = await dataset_row(self.session, dataset_id)
        if include_labels and labels_hidden(dataset, caller):
            raise ForbiddenError("Labels of this dataset are hidden from agent keys")
        series = await dataset_series(self.session, dataset.id)
        labels = await self._label_intervals(dataset.id) if include_labels else []
        names = [item.name for item in series]
        header = ["timestamp", *names]
        if include_labels:
            header.append(_label_column_name(names))
        return (
            f"dataset-{dataset.id}.csv",
            self._stream_csv(header, series, labels, include_labels),
        )

    async def _stream_csv(
        self,
        header: builtins.list[str],
        series: Sequence[DojoSeries],
        labels: Sequence[tuple[datetime, datetime]],
        include_labels: bool,
    ) -> AsyncIterator[str]:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(header)
        if not series:
            yield buf.getvalue()
            return

        cursors = [_SeriesCursor(self.session, item.id) for item in series]
        heap: builtins.list[tuple[datetime, int, float]] = []
        for index, cursor in enumerate(cursors):
            point = await cursor.next_point()
            if point is not None:
                heapq.heappush(heap, (point[0], index, point[1]))

        width = len(series)
        label_idx = 0
        written = 0
        while heap:
            ts, cells, touched = self._pop_timestamp_row(heap, width)
            for index in touched:
                point = await cursors[index].next_point()
                if point is not None:
                    heapq.heappush(heap, (point[0], index, point[1]))
            row: builtins.list[Any] = [ts.isoformat(), *cells]
            if include_labels:
                marked, label_idx = self._label_flag(ts, labels, label_idx)
                row.append(marked)
            writer.writerow(row)
            written += 1
            if written >= EXPORT_CHUNK_ROWS:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate(0)
                written = 0
        if buf.tell():
            yield buf.getvalue()

    @staticmethod
    def _pop_timestamp_row(
        heap: builtins.list[tuple[datetime, int, float]], width: int
    ) -> tuple[datetime, builtins.list[Any], builtins.list[int]]:
        ts = heap[0][0]
        cells: builtins.list[Any] = [""] * width
        touched: builtins.list[int] = []
        while heap and heap[0][0] == ts:
            _, index, val = heapq.heappop(heap)
            cells[index] = val
            touched.append(index)
        return ts, cells, touched

    @staticmethod
    def _label_flag(
        ts: datetime,
        labels: Sequence[tuple[datetime, datetime]],
        index: int,
    ) -> tuple[int, int]:
        while index < len(labels) and labels[index][1] < ts:
            index += 1
        marked = index < len(labels) and labels[index][0] <= ts <= labels[index][1]
        return (1 if marked else 0), index

    async def profile(
        self,
        dataset_id: str,
        series_id: str,
        caller: User | Agent | None = None,
    ) -> SeriesProfile:
        """How a series moves and relates to its own past, from its first values."""
        dataset = await dataset_row(self.session, dataset_id)
        series = await self.session.get(DojoSeries, series_id)
        if series is None or series.dataset_id != dataset_id:
            raise NotFoundError("Series not found")
        points, total = await self._profile_points(series_id, PROFILE_POINTS)
        return profile_series(
            series_id,
            series.name,
            points,
            total=total,
            labels=await self._visible_label_intervals(dataset, caller),
        )

    async def profile_dataset(
        self, dataset_id: str, caller: User | Agent | None = None
    ) -> DatasetProfile:
        """Every series of a dataset, how they move together, and its labels."""
        dataset = await dataset_row(self.session, dataset_id)
        rows = await dataset_series(self.session, dataset_id)
        share = DATASET_PROFILE_POINTS // max(len(rows), 1)
        series = []
        for row in rows:
            points, total = await self._profile_points(row.id, share)
            series.append((row.id, row.name, points, total))
        return profile_dataset(
            dataset_id,
            dataset.name,
            series,
            await self._visible_label_intervals(dataset, caller),
        )

    async def _profile_points(self, series_id: str, limit: int):
        total = await self.session.scalar(
            select(func.count()).where(DojoPoint.series_id == series_id)
        )
        rows = (
            await self.session.execute(
                select(DojoPoint.timestamp, DojoPoint.value)
                .where(DojoPoint.series_id == series_id)
                .order_by(DojoPoint.timestamp)
                .limit(limit)
            )
        ).all()
        return [(timestamp, value) for timestamp, value in rows], int(total or 0)

    async def _label_intervals(self, dataset_id: str):
        return [
            (label.start_at, label.end_at)
            for label in await dataset_labels(self.session, dataset_id)
        ]

    async def _visible_label_intervals(
        self, dataset: DojoDataset, caller: User | Agent | None
    ):
        if all_labels_hidden(dataset, caller):
            return []
        rows = await dataset_labels(self.session, dataset.id)
        if labels_hidden(dataset, caller):
            faults = injected(dataset)
            rows = [row for row in rows if row.id not in faults]
        return [(row.start_at, row.end_at) for row in rows]

    async def import_csv(
        self,
        body: bytes,
        query: CsvImportQuery,
        *,
        created_by: int | None,
        created_by_agent: Agent | None = None,
    ) -> DatasetView:
        await require_application_writes(self.session)
        if created_by_agent is not None and query.hide_labels:
            raise ForbiddenError(
                "Only a member may hide a dataset's labels from agent keys"
            )
        earlier = await self._earlier(
            query.request_id, "csv", created_by, created_by_agent
        )
        return earlier or await self._import_csv(
            body, query, created_by, created_by_agent
        )

    async def _import_csv(
        self,
        body: bytes,
        query: CsvImportQuery,
        created_by: int | None,
        created_by_agent: Agent | None,
    ) -> DatasetView:
        labels = LabelRuns() if query.label_column else None
        declared, points = read_points(body, query, labels)
        if len(declared) > MAX_DATASET_SERIES:
            raise _too_many_series()
        dataset = self._dataset(
            query.name,
            query.description,
            "csv",
            {
                "filename": query.filename,
                "layout": query.layout,
                "timestamp_column": query.timestamp_column,
                **({"label_column": query.label_column} if labels else {}),
                **({"labels_hidden": True} if query.hide_labels else {}),
            },
            created_by,
            created_by_agent,
        )
        earlier = await self._claim(dataset, query.request_id, created_by_agent)
        if earlier is not None:
            return earlier
        series = {
            name: _Series(id=str(uuid4()), position=position, name=name)
            for position, name in enumerate(declared)
        }
        total = 0
        batch: list[tuple[str, datetime, float]] = []
        for name, timestamp, value in points:
            item = series.get(name)
            if item is None:
                if len(series) >= MAX_DATASET_SERIES:
                    raise _too_many_series()
                item = series[name] = _Series(
                    id=str(uuid4()), position=len(series), name=name
                )
            item.add(timestamp)
            total += 1
            if total > MAX_DATASET_POINTS:
                raise _too_many_points()
            batch.append((item.id, timestamp, value))
            if len(batch) >= COPY_BATCH:
                await self._store_series(dataset.id, series.values())
                await self._copy(batch, series)
                batch = []
        if total == 0:
            raise ValidationError("The CSV contains no values")
        await self._store_series(dataset.id, series.values())
        await self._copy(batch, series)
        if labels is not None:
            self.add_labels(
                dataset.id,
                labels.intervals,
                f"Marked in {query.label_column!r} of the file",
                created_by,
            )
        return await self._finish(dataset, series.values())

    async def import_values(
        self,
        name: str,
        description: str,
        origin: str,
        source: dict,
        series: dict[str, builtins.list[tuple[datetime, float]]],
        *,
        created_by: int | None,
        created_by_agent: Agent | None = None,
        labels: Iterable[tuple[datetime, datetime]] = (),
        label_note: str = "",
    ) -> DatasetView:
        """Store series held in memory as a new dataset, with labels, at once."""
        await require_application_writes(self.session)
        if len(series) > MAX_DATASET_SERIES:
            raise _too_many_series()
        if sum(len(values) for values in series.values()) > MAX_DATASET_POINTS:
            raise _too_many_points()
        dataset = self._dataset(
            name, description, origin, source, created_by, created_by_agent
        )
        items = {
            label: _Series(id=str(uuid4()), position=position, name=label)
            for position, label in enumerate(series)
        }
        await self._store_series(dataset.id, items.values())
        for label, values in series.items():
            item = items[label]
            for start in range(0, len(values), COPY_BATCH):
                chunk = values[start : start + COPY_BATCH]
                for timestamp, _ in chunk:
                    item.add(timestamp)
                await self._copy(
                    [(item.id, timestamp, value) for timestamp, value in chunk], items
                )
        self.add_labels(dataset.id, labels, label_note, created_by)
        return await self._finish(dataset, items.values())

    def add_labels(
        self,
        dataset_id: str,
        intervals: Iterable[tuple[datetime, datetime]],
        note: str,
        created_by: int | None,
    ) -> None:
        """Labels that come with new values, in the transaction that stores them.

        They come from one ordered source, so they cannot overlap. A label of
        a single value lasts a millisecond, since a label must end after it
        starts.
        """
        intervals = list(intervals)
        if len(intervals) > MAX_DATASET_LABELS:
            raise ValidationError(
                f"The file marks {len(intervals)} anomalies; a dataset holds at "
                f"most {MAX_DATASET_LABELS} labels"
            )
        for start_at, end_at in intervals:
            self.session.add(
                DojoLabel(
                    id=str(uuid4()),
                    dataset_id=dataset_id,
                    start_at=start_at,
                    end_at=max(end_at, start_at + SINGLE_VALUE),
                    note=note,
                    created_by=created_by,
                )
            )

    async def import_history(
        self,
        request: DatasetFromHistory,
        *,
        created_by: int | None,
        created_by_agent: Agent | None = None,
    ) -> DatasetView:
        await require_application_writes(self.session)
        _require_hide_labels_allowed(request.hide_labels, created_by_agent)
        earlier = await self._earlier(
            request.request_id, "history", created_by, created_by_agent
        )
        if earlier is not None:
            return earlier
        snapshot = await read_collection_runtime(self.session)
        streams = {
            stream.definition.id: stream
            for stream in snapshot.catalog.streams()
            if stream.value_type == "number"
        }
        missing = [item for item in request.reading_ids if item not in streams]
        if missing:
            raise ValidationError(
                f"Not numeric catalogue readings: {', '.join(missing[:5])}"
            )
        chosen = [streams[item] for item in request.reading_ids]
        # Without a start, everything retention has kept so far is copied.
        window = (
            *(() if request.start is None else (Telemetry.timestamp >= request.start,)),
            Telemetry.timestamp < request.end,
            Telemetry.value.is_not(None),
        )

        def recorded(stream):
            return (
                Telemetry.reading_id == stream.reading_id,
                *window,
            )

        total = 0
        for stream in chosen:
            total += await self.session.scalar(
                select(func.count()).select_from(Telemetry).where(*recorded(stream))
            )
            if total > MAX_DATASET_POINTS:
                raise _too_many_points()
        if total == 0:
            raise ValidationError("The chosen readings recorded nothing in this window")
        dataset = self._dataset(
            request.name,
            request.description,
            "history",
            {
                "reading_ids": request.reading_ids,
                "start": request.start.isoformat() if request.start else None,
                "end": request.end.isoformat(),
                "has_delivery_order": True,
                "collection_revision": snapshot.revision,
                **({"labels_hidden": True} if request.hide_labels else {}),
            },
            created_by,
            created_by_agent,
        )
        earlier = await self._claim(dataset, request.request_id, created_by_agent)
        if earlier is not None:
            return earlier
        names = _unique_names(stream.definition.label for stream in chosen)
        series = [
            _Series(
                id=str(uuid4()),
                position=position,
                name=name,
                unit=stream.definition.unit,
                reading_id=stream.definition.id,
            )
            for position, (name, stream) in enumerate(zip(names, chosen, strict=True))
        ]
        await self._store_series(dataset.id, series)
        copied = 0
        for item, stream in zip(series, chosen, strict=True):
            await self.session.execute(
                insert(DojoPoint).from_select(
                    list(HISTORY_POINT_COLUMNS),
                    select(
                        literal(item.id, Text),
                        Telemetry.timestamp,
                        Telemetry.value,
                        Telemetry.log_seq,
                        Telemetry.received_at,
                    )
                    .where(*recorded(stream))
                    .limit(MAX_DATASET_POINTS - copied + 1),
                )
            )
            await self._measure(item)
            copied += item.point_count
            if copied > MAX_DATASET_POINTS:
                raise _too_many_points()
        return await self._finish(dataset, series)

    async def inject_faults(
        self,
        dataset_id: str,
        request: DatasetWithFaults,
        *,
        created_by: int | None,
        created_by_agent: Agent | None = None,
        extras: Sequence[dict] | None = None,
        source_extra: dict | None = None,
    ) -> DatasetView:
        """Copy a dataset with faults written in, each one a new label.

        The copy keeps the source's labels and readings, so a run on it is
        scored on every known problem, injected or not. ``extras`` adds facts
        to each fault's record, and ``source_extra`` to the copy's source,
        such as a protocol suite's cell and role.
        """
        await require_application_writes(self.session)
        source = await dataset_row(self.session, dataset_id)
        if all_labels_hidden(source, created_by_agent):
            raise ForbiddenError(
                "Cannot inject faults into a dataset whose labels are hidden "
                "from agent keys"
            )
        originals = await dataset_series(self.session, source.id)
        cut = request.end_at
        labels = [
            label
            for label in await dataset_labels(self.session, source.id)
            if cut is None or label.start_at <= cut
        ]
        planned = await plan_faults(
            self.session,
            request.faults,
            {item.id: item for item in originals},
            labels,
            cut,
        )
        copies = {
            item.id: _Series(
                id=str(uuid4()),
                position=item.position,
                name=item.name,
                unit=item.unit,
                reading_id=item.reading_id,
            )
            for item in originals
        }
        notes = [item.note() for item in planned]
        label_ids = [str(uuid4()) for _ in planned]
        faults = [
            {
                **item.fault.model_dump(mode="json"),
                "series_id": copies[item.fault.series_id].id,
                "with_series": [copies[name].id for name in item.fault.with_series],
                "size": item.targets[0].size,
                "sigma": item.targets[0].sigma,
                "sigmas": item.sigmas,
                "label_id": label_id,
                "label_end": item.interval[1].isoformat(),
                "note": note,
                **(extras[number] if extras else {}),
            }
            for number, (item, note, label_id) in enumerate(
                zip(planned, notes, label_ids, strict=True)
            )
        ]
        dataset = self._dataset(
            request.name,
            request.description,
            source.origin,
            {
                **{
                    key: value
                    for key, value in source.source.items()
                    if key not in ("faults", "protocol")
                },
                "copied_from": source.id,
                "faults": faults,
                **(source_extra or {}),
            },
            created_by,
            created_by_agent,
        )
        await self._store_series(dataset.id, copies.values())
        for original in originals:
            copy = copies[original.id]
            await self.session.execute(
                insert(DojoPoint).from_select(
                    list(HISTORY_POINT_COLUMNS),
                    select(
                        literal(copy.id, Text),
                        DojoPoint.timestamp,
                        written_value(planned, original.id),
                        DojoPoint.log_seq,
                        DojoPoint.received_at,
                    ).where(
                        DojoPoint.series_id == original.id,
                        kept(planned, original.id, cut),
                    ),
                )
            )
            await self._measure(copy)
        intervals = [
            (
                str(uuid4()),
                label.start_at,
                min(label.end_at, cut) if cut else label.end_at,
                label.note,
                label.rule,
                label.suggested_by_agent,
            )
            for label in labels
        ]
        intervals += [
            (label_id, *item.interval, note, "", None)
            for item, note, label_id in zip(planned, notes, label_ids, strict=True)
        ]
        self.session.add_all(
            DojoLabel(
                id=label_id,
                dataset_id=dataset.id,
                start_at=start,
                end_at=end,
                note=note,
                rule=rule,
                suggested_by_agent=agent,
                created_by=created_by,
            )
            for label_id, start, end, note, rule, agent in intervals
        )
        return await self._finish(dataset, copies.values())

    async def _measure(self, item: _Series) -> None:
        """Read back how many values a series holds and when."""
        count, start, end = (
            await self.session.execute(
                select(
                    func.count(),
                    func.min(DojoPoint.timestamp),
                    func.max(DojoPoint.timestamp),
                ).where(DojoPoint.series_id == item.id)
            )
        ).one()
        item.point_count, item.start_at, item.end_at = count, start, end

    def _dataset(self, name, description, origin, source, created_by, agent=None):
        dataset = DojoDataset(
            id=str(uuid4()),
            name=self._name(name),
            description=description,
            origin=origin,
            source=source,
            created_by=created_by,
            created_by_agent=agent.name if agent else None,
            created_by_agent_id=agent.id if agent else None,
            point_count=0,
        )
        self.session.add(dataset)
        return dataset

    async def _earlier(
        self,
        request_id: UUID | None,
        origin: str,
        created_by: int | None,
        agent: Agent | None,
    ) -> DatasetView | None:
        """The dataset an earlier attempt of the same import made, if any."""
        if request_id is None:
            return None
        row = await self.session.scalar(
            select(DojoDataset).where(DojoDataset.request_id == str(request_id))
        )
        if row is None:
            return None
        if (row.origin, row.created_by, row.created_by_agent_id) != (
            origin,
            created_by,
            agent.id if agent else None,
        ):
            raise ConflictError(
                "This request id already made another dataset; send a new one"
            )
        return await self.get(row.id)

    async def _claim(
        self, dataset: DojoDataset, request_id: UUID | None, agent: Agent | None
    ) -> DatasetView | None:
        """Store a new dataset's row first, so a retry running alongside waits.

        When an attempt already running commits first, its dataset is returned
        and this one is dropped before it copies anything.
        """
        if request_id is None:
            return None
        dataset.request_id = str(request_id)
        self.session.expunge(dataset)
        try:
            async with self.session.begin_nested():
                self.session.add(dataset)
                await self.session.flush()
        except IntegrityError:
            return await self._earlier(
                request_id, dataset.origin, dataset.created_by, agent
            )
        return None

    async def _store_series(self, dataset_id: str, series: Iterable[_Series]) -> None:
        new = [item for item in series if not item.stored]
        if not new:
            return
        await self.session.flush()
        await self.session.execute(
            insert(DojoSeries),
            [
                {
                    "id": item.id,
                    "dataset_id": dataset_id,
                    "position": item.position,
                    "name": item.name,
                    "unit": item.unit,
                    "reading_id": item.reading_id,
                    "point_count": 0,
                }
                for item in new
            ],
        )
        for item in new:
            item.stored = True

    async def _copy(self, batch, series) -> None:
        if not batch:
            return
        connection = await self.session.connection()
        raw = await connection.get_raw_connection()
        try:
            await raw.driver_connection.copy_records_to_table(
                DojoPoint.__tablename__, records=batch, columns=POINT_COLUMNS
            )
        except UniqueViolationError:
            names = {item.id: item.name for item in series.values()}
            raise ValidationError(
                "A series has two values for the same timestamp"
                f" ({names[batch[0][0]]!r} or another)"
            ) from None

    async def _finish(self, dataset, series: Iterable[_Series]) -> DatasetView:
        series = list(series)
        for item in series:
            await self.session.execute(
                update(DojoSeries)
                .where(DojoSeries.id == item.id)
                .values(
                    point_count=item.point_count,
                    start_at=item.start_at,
                    end_at=item.end_at,
                )
            )
        # Series a wide CSV declared but never filled are not worth keeping.
        await self.session.execute(
            delete(DojoSeries).where(
                DojoSeries.dataset_id == dataset.id, DojoSeries.point_count == 0
            )
        )
        filled = [item for item in series if item.point_count]
        dataset.point_count = sum(item.point_count for item in filled)
        if not filled:
            raise ValidationError("The dataset contains no values")
        if dataset.point_count > MAX_DATASET_POINTS:
            raise _too_many_points()
        dataset.start_at = min(item.start_at for item in filled if item.start_at)
        dataset.end_at = max(item.end_at for item in filled if item.end_at)
        await self.session.commit()
        return await self.get(dataset.id)

    @staticmethod
    def _name(value: str) -> str:
        name = value.strip()
        if not name:
            raise ValidationError("Dataset name must not be empty")
        return name

    @staticmethod
    def _summary(row: DojoDataset, series_count: int) -> DatasetSummary:
        return DatasetSummary(
            id=row.id,
            name=row.name,
            description=row.description,
            origin=cast(DatasetOrigin, row.origin),
            point_count=row.point_count,
            series_count=series_count,
            start_at=row.start_at,
            end_at=row.end_at,
            created_by=row.created_by,
            created_by_agent=row.created_by_agent,
            labels_hidden=dataset_hides_labels(row),
            created_at=row.created_at,
        )
