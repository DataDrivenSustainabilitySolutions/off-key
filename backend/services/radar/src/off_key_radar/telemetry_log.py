"""Read a monitor's telemetry from the stored log, in commit order.

The collector appends every accepted reading to ``telemetry`` and takes each
row's ``log_seq`` under one lock until it commits, so positions commit in order:
once a reader has seen a position, no smaller one can still appear. A monitor
saves the position it has processed with its checkpoint, in the same
transaction as its evidence, and continues after it on restart. Nothing is
dropped for being slow; a reader that falls behind catches up.

Every reading carries the time the collector received it, and the monitor's
clocks follow that time while it works through the log, so a replayed backlog
is judged as it was live, the same way a Dojo replay is. Once caught up, the
clocks follow the wall clock, so a silent reading still goes stale.
"""

import asyncio
import heapq
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from off_key_core.config.logs import logger
from off_key_core.schemas.collection_policy import (
    CLOCK_SKEW_MARGIN_SECONDS,
    DEFAULT_INGEST_MAX_PAST_SECONDS,
)
from sqlalchemy import bindparam, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .coverage import CoverageTracker
from .models import Reading

DEFAULT_MAX_LATENESS_SECONDS = DEFAULT_INGEST_MAX_PAST_SECONDS
HEAD_RECENT_WINDOW_SECONDS = 86_400.0
MAX_REORDER_BUFFER = 4096

_READ = text("""
    SELECT
        log_seq,
        reading_id,
        timestamp,
        COALESCE(received_at, timestamp) AS received_at,
        value,
        value_bool,
        value_text
    FROM telemetry
    WHERE reading_id IN :readings AND log_seq > :position
    ORDER BY log_seq
    LIMIT :limit
""").bindparams(bindparam("readings", expanding=True))

_READ_BOUNDED = text("""
    SELECT
        log_seq,
        reading_id,
        timestamp,
        COALESCE(received_at, timestamp) AS received_at,
        value,
        value_bool,
        value_text
    FROM telemetry
    WHERE reading_id IN :readings
      AND log_seq > :position
      AND timestamp >= :since
    ORDER BY log_seq
    LIMIT :limit
""").bindparams(bindparam("readings", expanding=True))

_HEAD = text("""
    SELECT max(log_seq) AS log_seq, max(COALESCE(received_at, timestamp)) AS watermark
    FROM telemetry
    WHERE reading_id IN :readings
""").bindparams(bindparam("readings", expanding=True))

_HEAD_RECENT = text("""
    SELECT max(log_seq) AS log_seq, max(COALESCE(received_at, timestamp)) AS watermark
    FROM telemetry
    WHERE reading_id IN :readings AND timestamp >= :since
""").bindparams(bindparam("readings", expanding=True))

_POSITION_TIMESTAMP = text("""
    SELECT COALESCE(received_at, timestamp)
    FROM telemetry
    WHERE reading_id IN :readings AND log_seq = :position
    LIMIT 1
""").bindparams(bindparam("readings", expanding=True))

_OLDEST_CHUNK_START = text("""
    SELECT min(range_start)
    FROM timescaledb_information.chunks
    WHERE hypertable_schema = 'public' AND hypertable_name = 'telemetry'
""")


def _row_scalar_value(row: Any) -> float | bool | str | None:
    value = row.value
    if value is not None:
        return value
    value_bool = getattr(row, "value_bool", None)
    if value_bool is not None:
        return value_bool
    return getattr(row, "value_text", None)


class LogClock:
    """The monitor's wall and receipt clock.

    While a monitor works through the log it reads the receipt time of the
    reading in hand, so a backlog is judged as it was live. Once it has caught
    up, the clock follows the wall clock, so silent readings still age. Once
    set it never runs backwards; before the first reading it reads the wall
    clock.
    """

    def __init__(self) -> None:
        self.now: float | None = None

    def advance(self, seconds: float) -> None:
        if self.now is None or seconds > self.now:
            self.now = seconds

    def __call__(self) -> float:
        return time.time() if self.now is None else self.now


class EventTimeReorderBuffer:
    """Bounded min-heap reordering readings by ``(event_at, log_seq)``."""

    def __init__(
        self,
        window_seconds: float,
        *,
        max_size: int = MAX_REORDER_BUFFER,
    ) -> None:
        if window_seconds <= 0.0:
            raise ValueError("Reorder window must be positive")
        self.window_seconds = float(window_seconds)
        self.max_size = max(1, int(max_size))
        self._heap: list[tuple[datetime, int, float, Reading]] = []
        self._max_seen_event_at: datetime | None = None
        self._emitted_watermark: datetime | None = None

    @property
    def empty(self) -> bool:
        return not self._heap

    def __len__(self) -> int:
        return len(self._heap)

    def min_buffered_log_seq(self) -> int | None:
        if not self._heap:
            return None
        return min(entry[1] for entry in self._heap)

    def push(self, reading: Reading, receipt_seconds: float) -> bool:
        """Buffer ``reading``, or return False when behind the emitted watermark."""
        event_at = reading.effective_event_at
        if self._emitted_watermark is not None and event_at < self._emitted_watermark:
            return False
        seq = reading.log_seq if reading.log_seq is not None else 0
        heapq.heappush(self._heap, (event_at, seq, receipt_seconds, reading))
        if self._max_seen_event_at is None or event_at > self._max_seen_event_at:
            self._max_seen_event_at = event_at
        return True

    def pop_ready(self, *, receipt_now: float | None = None) -> list[Reading]:
        """Release buffered readings whose reorder window has closed."""
        ready: list[Reading] = []
        event_cutoff = (
            self._max_seen_event_at - timedelta(seconds=self.window_seconds)
            if self._max_seen_event_at is not None
            else None
        )
        receipt_cutoff = (
            receipt_now - self.window_seconds if receipt_now is not None else None
        )
        while self._heap:
            event_at, _, pushed_receipt, _ = self._heap[0]
            overflow = len(self._heap) > self.max_size
            event_ready = event_cutoff is not None and event_at <= event_cutoff
            idle_ready = receipt_cutoff is not None and pushed_receipt <= receipt_cutoff
            if not (overflow or event_ready or idle_ready):
                break
            popped_event, _, _, reading = heapq.heappop(self._heap)
            if (
                self._emitted_watermark is None
                or popped_event > self._emitted_watermark
            ):
                self._emitted_watermark = popped_event
            ready.append(reading)
        return ready


async def _no_handler(reading: Reading) -> None:
    raise RuntimeError("Set a handler before reading the log")


class TelemetryLogReader:
    """Hand each new row of a monitor's readings to one handler, in order."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        readings: Iterable[str],
        *,
        clock: LogClock,
        coverage: CoverageTracker | None = None,
        poll_seconds: float = 0.5,
        batch_size: int = 500,
        max_lateness_seconds: float = DEFAULT_MAX_LATENESS_SECONDS,
        out_of_order_seconds: float = 0.0,
    ) -> None:
        self.session_factory = session_factory
        self.readings = sorted(set(readings))
        if not self.readings:
            raise ValueError("A monitor reads at least one reading")
        self.clock = clock
        self.coverage = coverage if coverage is not None else CoverageTracker()
        self.poll_seconds = poll_seconds
        self.batch_size = batch_size
        self.max_lateness_seconds = max(0.0, max_lateness_seconds)
        self.out_of_order_seconds = max(0.0, float(out_of_order_seconds))
        self._reorder: EventTimeReorderBuffer | None = (
            EventTimeReorderBuffer(self.out_of_order_seconds)
            if self.out_of_order_seconds > 0.0
            else None
        )
        # The last position read and handed over; None before placing.
        self.cursor: int | None = None
        # The last position the monitor has processed. Its handler records it,
        # under the same lock its checkpoints take, so a checkpoint always
        # holds the position of exactly the readings its state contains.
        self.position: int | None = None
        # Chunk-exclusion watermark anchored to the monitor's own read progress.
        self.watermark_timestamp: datetime | None = None
        self._processed_watermark: datetime | None = None
        self.handler: Callable[[Reading], Awaitable[None]] = _no_handler
        self.message_count = 0
        self.error_count = 0
        self.caught_up = False
        self.last_read_at: float | None = None
        # Receipt time of the newest row read; how far behind a reader is that
        # has not caught up.
        self.read_received_at: datetime | None = None
        self._failing_since: float | None = None
        self._shutdown = asyncio.Event()
        self._task: asyncio.Task | None = None

    def set_handler(self, handler: Callable[[Reading], Awaitable[None]]) -> None:
        self.handler = handler

    async def place(
        self,
        position: int | None,
        *,
        watermark_timestamp: datetime | None = None,
    ) -> None:
        """Continue after ``position``, or after the newest row when None."""
        watermark = (
            watermark_timestamp.astimezone(UTC)
            if watermark_timestamp is not None
            else None
        )
        if position is None:
            now = datetime.now(UTC)
            recent_since = now - timedelta(
                seconds=max(HEAD_RECENT_WINDOW_SECONDS, self.max_lateness_seconds)
            )
            async with self.session_factory() as session:
                row = (
                    await session.execute(
                        _HEAD_RECENT,
                        {"readings": self.readings, "since": recent_since},
                    )
                ).one()
                if row.log_seq is None:
                    row = (
                        await session.execute(_HEAD, {"readings": self.readings})
                    ).one()
            position = row.log_seq or 0
            watermark = row.watermark.astimezone(UTC) if row.watermark else None
        elif position > 0 and watermark is None:
            async with self.session_factory() as session:
                found = await session.scalar(
                    _POSITION_TIMESTAMP,
                    {"readings": self.readings, "position": position},
                )
            if found is not None:
                watermark = found.astimezone(UTC)

        self.cursor = self.position = position
        self.watermark_timestamp = self._processed_watermark = watermark
        await self._check_retention_gap()

    async def _check_retention_gap(self) -> bool:
        """Record a coverage gap when dropped chunks overtake our saved watermark."""
        if self.cursor is None or self.cursor <= 0 or self.watermark_timestamp is None:
            return False
        try:
            async with self.session_factory() as session:
                oldest = await session.scalar(_OLDEST_CHUNK_START)
        except SQLAlchemyError:
            return False
        if oldest is None:
            return False
        oldest_utc = oldest.astimezone(UTC)
        watermark_utc = self.watermark_timestamp.astimezone(UTC)
        if watermark_utc < oldest_utc:
            self.coverage.record_possible_gap("telemetry_retention_gap")
            logger.warning(
                "event=radar.log_retention_gap position=%d watermark=%s "
                "oldest_chunk=%s",
                self.cursor,
                watermark_utc.isoformat(),
                oldest_utc.isoformat(),
            )
            self.watermark_timestamp = oldest_utc
            return True
        return False

    async def start(self) -> None:
        """Read from the placed position until stopped."""
        if self.cursor is None:
            raise RuntimeError("Place the reader before reading the log")
        self._shutdown.clear()
        self._task = asyncio.create_task(self._run())
        logger.info(
            "event=radar.log_reader_started readings=%d position=%d",
            len(self.readings),
            self.position,
        )

    async def stop(self) -> None:
        """Finish the row in hand, then stop; never interrupt a handler."""
        self._shutdown.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def _run(self) -> None:
        delay = self.poll_seconds
        while not self._shutdown.is_set():
            read_at = time.time()
            was_failing = self._failing_since is not None
            try:
                if was_failing:
                    await self._check_retention_gap()
                rows = await self._read()
            except Exception as error:
                self.error_count += 1
                if self._failing_since is None:
                    self._failing_since = time.monotonic()
                logger.warning("event=radar.log_read_failed error=%s", error)
                await self._pause(delay)
                delay = min(delay * 2, 30.0)
                continue
            self._failing_since = None
            delay = self.poll_seconds
            self.last_read_at = time.monotonic()
            # A read shorter than a batch is the tail of the log. Its last row
            # may form no step of its own (a reading the next one completes),
            # so each of its steps refreshes the observation and the monitor
            # shows the last step it took. A full batch samples only its end.
            tail = len(rows) < self.batch_size
            for index, row in enumerate(rows, start=1):
                if self._shutdown.is_set():
                    return
                await self._hand_over(row, sample=tail or index == len(rows))
            if not rows:
                await self._advance_idle_clock(read_at)
            self.caught_up = len(rows) < self.batch_size
            if self.caught_up:
                await self._pause(self.poll_seconds)

    async def _advance_idle_clock(self, read_at: float) -> None:
        # Caught up: follow the wall clock as of this read. A batch the
        # collector commits later keeps its earlier receipt times.
        # Keep watermark_timestamp anchored strictly to observed event times so
        # idle periods never push chunk exclusion past delayed or backfilled batches.
        self.clock.advance(read_at)
        if self._reorder is not None:
            for ready in self._reorder.pop_ready(receipt_now=self.clock()):
                await self._deliver(ready)

    async def _read(self) -> list[Any]:
        params: dict[str, Any] = {
            "readings": self.readings,
            "position": self.cursor,
            "limit": self.batch_size,
        }
        if self.watermark_timestamp is not None:
            statement = _READ_BOUNDED
            lateness = (
                max(self.max_lateness_seconds, self.out_of_order_seconds)
                + CLOCK_SKEW_MARGIN_SECONDS
            )
            params["since"] = self.watermark_timestamp - timedelta(seconds=lateness)
        else:
            statement = _READ
        async with self.session_factory() as session:
            result = await session.execute(statement, params)
            return list(result.all())

    async def _deliver(self, reading: Reading) -> None:
        await self.handler(reading)
        self.message_count += 1

    async def _hand_over(self, row: Any, *, sample: bool = False) -> None:
        event_at = row.timestamp.astimezone(UTC)
        raw_received = getattr(row, "received_at", None)
        received_at = (
            raw_received.astimezone(UTC) if raw_received is not None else event_at
        )
        self.clock.advance(received_at.timestamp())
        self.read_received_at = received_at
        self.coverage.record_received()
        reading = Reading(
            reading_id=row.reading_id,
            value=_row_scalar_value(row),
            received_at=received_at,
            received_monotonic=self.clock(),
            event_at=event_at,
            log_seq=row.log_seq,
            sample=sample,
        )
        if self._reorder is None:
            await self._deliver(reading)
            self.cursor = row.log_seq
            if (
                self.watermark_timestamp is None
                or received_at > self.watermark_timestamp
            ):
                self.watermark_timestamp = received_at
            return

        accepted = self._reorder.push(reading, self.clock())
        self.cursor = row.log_seq
        if self.watermark_timestamp is None or received_at > self.watermark_timestamp:
            self.watermark_timestamp = received_at
        if not accepted:
            self.coverage.record_drop("late_event")
            self.position = (
                row.log_seq
                if self.position is None
                else max(self.position, row.log_seq)
            )
            return
        for ready in self._reorder.pop_ready(receipt_now=self.clock()):
            await self._deliver(ready)

    def processed_position(self) -> int:
        """The position a checkpoint saves; only a placed reader has one."""
        if self.position is None:
            raise RuntimeError("Place the reader before saving its position")
        if self._reorder is not None:
            earliest = self._reorder.min_buffered_log_seq()
            if earliest is not None:
                return min(self.position, max(0, earliest - 1))
        return self.position

    def processed_watermark(self) -> datetime | None:
        """Event timestamp matching ``processed_position``."""
        return self._processed_watermark

    def record_processed(self, log_seq: int, event_at: datetime | None = None) -> None:
        """The monitor's state now includes the reading at ``log_seq``."""
        self.position = (
            log_seq if self.position is None else max(self.position, log_seq)
        )
        if event_at is not None:
            event_utc = event_at.astimezone(UTC)
            if (
                self._processed_watermark is None
                or event_utc > self._processed_watermark
            ):
                self._processed_watermark = event_utc

    async def _pause(self, seconds: float) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._shutdown.wait(), seconds)

    def lag_seconds(self, now: datetime) -> float | None:
        """How far reading trails the log's newest row; 0 once caught up.

        None before the first read finishes. A reader that cannot reach the
        database keeps the lag of its last read; the heartbeat age shows the rest.
        """
        if self.caught_up:
            return 0.0
        if self.read_received_at is None:
            return None
        return max(0.0, (now - self.read_received_at).total_seconds())

    def get_health_status(self) -> dict[str, Any]:
        coverage = self.coverage.snapshot_json()
        status, reason = "healthy", "ok"
        if self._failing_since is not None:
            status, reason = "unhealthy", "log_unavailable"
        elif coverage["has_gaps"]:
            status, reason = "degraded", "coverage_gap"
        return {
            "status": status,
            "reason": reason,
            "position": self.position,
            "cursor": self.cursor,
            "caught_up": self.caught_up,
            "lag_seconds": self.lag_seconds(datetime.now(UTC)),
            "message_count": self.message_count,
            "error_count": self.error_count,
            "coverage": coverage,
        }
