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
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from off_key_core.config.logs import logger
from sqlalchemy import bindparam, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .coverage import CoverageTracker
from .models import Reading

DEFAULT_MAX_LATENESS_SECONDS = 3600.0
HEAD_RECENT_WINDOW_SECONDS = 86_400.0

_READ = text("""
    SELECT log_seq, reading_id, timestamp, value
    FROM telemetry
    WHERE reading_id IN :readings AND log_seq > :position
    ORDER BY log_seq
    LIMIT :limit
""").bindparams(bindparam("readings", expanding=True))

_READ_BOUNDED = text("""
    SELECT log_seq, reading_id, timestamp, value
    FROM telemetry
    WHERE reading_id IN :readings
      AND log_seq > :position
      AND timestamp >= :since
    ORDER BY log_seq
    LIMIT :limit
""").bindparams(bindparam("readings", expanding=True))

_HEAD = text("""
    SELECT max(log_seq) AS log_seq, max(timestamp) AS watermark
    FROM telemetry
    WHERE reading_id IN :readings
""").bindparams(bindparam("readings", expanding=True))

_HEAD_RECENT = text("""
    SELECT max(log_seq) AS log_seq, max(timestamp) AS watermark
    FROM telemetry
    WHERE reading_id IN :readings AND timestamp >= :since
""").bindparams(bindparam("readings", expanding=True))

_POSITION_TIMESTAMP = text("""
    SELECT timestamp
    FROM telemetry
    WHERE reading_id IN :readings AND log_seq = :position
    LIMIT 1
""").bindparams(bindparam("readings", expanding=True))

_OLDEST_CHUNK_START = text("""
    SELECT min(range_start)
    FROM timescaledb_information.chunks
    WHERE hypertable_schema = 'public' AND hypertable_name = 'telemetry'
""")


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
            watermark = row.watermark.astimezone(UTC) if row.watermark else now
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
                self._advance_idle_clock(read_at)
            self.caught_up = len(rows) < self.batch_size
            if self.caught_up:
                await self._pause(self.poll_seconds)

    def _advance_idle_clock(self, read_at: float) -> None:
        # Caught up: follow the wall clock as of this read. A batch the
        # collector commits later keeps its earlier receipt times.
        self.clock.advance(read_at)
        if self.watermark_timestamp is not None:
            now_utc = datetime.fromtimestamp(read_at, tz=UTC)
            if now_utc > self.watermark_timestamp:
                self.watermark_timestamp = now_utc

    async def _read(self) -> list[Any]:
        params: dict[str, Any] = {
            "readings": self.readings,
            "position": self.cursor,
            "limit": self.batch_size,
        }
        if self.watermark_timestamp is not None:
            statement = _READ_BOUNDED
            params["since"] = self.watermark_timestamp - timedelta(
                seconds=self.max_lateness_seconds
            )
        else:
            statement = _READ
        async with self.session_factory() as session:
            result = await session.execute(statement, params)
            return list(result.all())

    async def _hand_over(self, row: Any, *, sample: bool = False) -> None:
        received = row.timestamp.astimezone(UTC)
        self.clock.advance(received.timestamp())
        self.coverage.record_received()
        reading = Reading(
            reading_id=row.reading_id,
            value=row.value,
            received_at=received,
            received_monotonic=self.clock(),
            log_seq=row.log_seq,
            sample=sample,
        )
        await self.handler(reading)
        self.cursor = row.log_seq
        if self.watermark_timestamp is None or received > self.watermark_timestamp:
            self.watermark_timestamp = received
        self.message_count += 1

    def processed_position(self) -> int:
        """The position a checkpoint saves; only a placed reader has one."""
        if self.position is None:
            raise RuntimeError("Place the reader before saving its position")
        return self.position

    def processed_watermark(self) -> datetime | None:
        """Receipt timestamp matching ``processed_position``."""
        return self._processed_watermark

    def record_processed(
        self, log_seq: int, received_at: datetime | None = None
    ) -> None:
        """The monitor's state now includes the reading at ``log_seq``."""
        self.position = log_seq
        if received_at is not None:
            received_utc = received_at.astimezone(UTC)
            if (
                self._processed_watermark is None
                or received_utc > self._processed_watermark
            ):
                self._processed_watermark = received_utc

    async def _pause(self, seconds: float) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._shutdown.wait(), seconds)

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
            "message_count": self.message_count,
            "error_count": self.error_count,
            "coverage": coverage,
        }
