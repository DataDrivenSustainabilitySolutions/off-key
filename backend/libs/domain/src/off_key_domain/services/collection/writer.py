"""Atomic direct-to-TimescaleDB writer for telemetry and collection_state."""

import asyncio
import logging
import random
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any, TypeGuard, cast

from off_key_core.config.logging_errors import safe_error_text
from off_key_core.config.logs import log_performance, logger
from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.models import CollectionState, Telemetry
from off_key_core.db.worker_ownership import WorkerOwnership, WorkerOwnershipLost
from sqlalchemy import CursorResult, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .models import (
    CollectionStateUpdate,
    CollectionWriteItem,
    HealthStatus,
    WriteBatch,
    WriterHealthStatus,
    WriterPerformanceMetrics,
    WriteStatus,
)


class PermanentRecordError(Exception):
    """A database rejection that retrying the same record cannot resolve."""


def _is_permanent_record_error(error: SQLAlchemyError) -> TypeGuard[DBAPIError]:
    if not isinstance(error, DBAPIError):
        return False
    sqlstate = getattr(error.orig, "sqlstate", None) or getattr(
        error.orig, "pgcode", ""
    )
    # Data exceptions and row constraints can be isolated. Connection, schema,
    # permission, foreign-key and unknown failures remain retryable.
    return bool(sqlstate) and (
        sqlstate.startswith("22")
        or sqlstate in {"23502", "23514"}
        or (sqlstate == "54000" and "index row" in str(error.orig).lower())
    )


class TelemetryWriter:
    """Bounded, fenced, atomic batch writer for telemetry and collection_state.

    Every committed batch writes ``telemetry`` (when present, under
    ``TELEMETRY_LOG_LOCK`` for commit-ordered ``log_seq`` visibility) and
    ``collection_state`` upserts inside the same PostgreSQL transaction, fenced
    by ``WorkerOwnership``. Post-commit callbacks fire strictly after commit.
    """

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        *,
        batch_size: int = 100,
        batch_timeout: float = 1.0,
        max_retries: int = 3,
        retry_base_delay: float = 0.5,
        retry_max_delay: float = 30.0,
        graceful_shutdown_timeout: float = 10.0,
        health_monitor_interval: float = 60.0,
        on_committed: Callable[[list[CollectionWriteItem]], None] | None = None,
        on_rejected: Callable[[CollectionWriteItem], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self.ownership: WorkerOwnership | None = None

        self.batch_size = batch_size
        self.batch_timeout = batch_timeout
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.retry_max_delay = retry_max_delay
        self.graceful_shutdown_timeout = graceful_shutdown_timeout
        self.health_monitor_interval = health_monitor_interval
        self._on_committed = on_committed
        self._on_rejected = on_rejected

        self.pending_batch = WriteBatch()
        self.processing_batches: dict[str, WriteBatch] = {}

        self.total_records_received = 0
        self.total_records_written = 0
        self.last_successful_write_at: datetime | None = None
        self.total_records_failed = 0
        self.total_records_rejected = 0
        self.total_batches_processed = 0
        self.total_batches_failed = 0
        self.write_latency_sum = 0.0
        self.write_latency_count = 0

        self._writer_task: asyncio.Task[None] | None = None
        self._health_task: asyncio.Task[None] | None = None
        self._batch_capacity = asyncio.Condition()
        self._next_batch_id = 0
        self._shutdown_event = asyncio.Event()
        self._batch_ready_event = asyncio.Event()
        self._fatal_error: BaseException | None = None

        self._log_context = {"component": "telemetry_writer", "service": "tactic"}

    def get_jittered_backoff_delay(self, attempt: int) -> float:
        base = min(self.retry_base_delay * (2**attempt), self.retry_max_delay)
        return base * (0.5 + random.random() * 0.5)

    @property
    def queued_records(self) -> int:
        """Items accepted by the writer but not yet committed."""
        return self.pending_batch.size() + sum(
            batch.size() for batch in self.processing_batches.values()
        )

    @property
    def queue_capacity(self) -> int:
        """One pending plus one in-flight batch."""
        return 2 * self.batch_size

    @property
    def available_capacity(self) -> int:
        """Free slots in the pending batch before backpressure applies."""
        return max(0, self.batch_size - self.pending_batch.size())

    @property
    def is_retrying(self) -> bool:
        return any(
            batch.status in {WriteStatus.RETRYING, WriteStatus.FAILED}
            for batch in self.processing_batches.values()
        )

    async def wait_for_capacity(self) -> int:
        """Wait until pending-batch capacity opens, returning free slots."""
        async with self._batch_capacity:
            await self._batch_capacity.wait_for(
                lambda: (
                    self.pending_batch.size() < self.batch_size
                    or self._shutdown_event.is_set()
                    or self._fatal_error is not None
                )
            )
            if self._fatal_error is not None:
                raise self._fatal_error
            return max(0, self.batch_size - self.pending_batch.size())

    @property
    def fatal_error(self) -> BaseException | None:
        return self._fatal_error

    async def start(self) -> None:
        if self._writer_task and not self._writer_task.done():
            return
        self._shutdown_event.clear()
        self._fatal_error = None
        self._writer_task = asyncio.create_task(
            self._writer_loop(), name="telemetry-writer-loop"
        )
        self._health_task = asyncio.create_task(
            self._health_monitor_loop(), name="telemetry-writer-health"
        )
        logger.info(
            "event=telemetry_writer.started batch_size=%s batch_timeout=%s",
            self.batch_size,
            self.batch_timeout,
            extra=self._log_context,
        )

    async def stop(self, *, drain: bool = True) -> list[CollectionWriteItem]:
        """Drain on normal shutdown; cancel immediately on ownership loss.

        Returns any uncommitted items left in memory so callers can clear
        uncommitted source-stamp leases cleanly.
        """
        self._shutdown_event.set()
        self._batch_ready_event.set()
        async with self._batch_capacity:
            self._batch_capacity.notify_all()
        try:
            if drain and self._writer_task and not self._writer_task.done():
                await asyncio.wait_for(
                    asyncio.shield(self._writer_task),
                    timeout=self.graceful_shutdown_timeout,
                )
        finally:
            tasks = [task for task in (self._writer_task, self._health_task) if task]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            uncommitted = list(self.pending_batch.items)
            for batch in self.processing_batches.values():
                uncommitted.extend(batch.items)
            self.pending_batch = WriteBatch()
            self.processing_batches.clear()
            if uncommitted:
                logger.error(
                    "event=telemetry_writer.shutdown_unwritten records_count=%s",
                    len(uncommitted),
                    extra=self._log_context,
                )
        return uncommitted

    async def drain(self) -> None:
        """Finish already-admitted writes before switching catalog revision."""
        self._batch_ready_event.set()
        while self.pending_batch.size() or self.processing_batches:
            if self._fatal_error is not None:
                raise self._fatal_error
            if self._writer_task is None or self._writer_task.done():
                raise RuntimeError("Telemetry writer stopped before draining")
            await asyncio.sleep(0.02)

    async def write_item(self, item: CollectionWriteItem) -> None:
        """Queue one atomic item, blocking when pending batch reaches capacity."""
        async with self._batch_capacity:
            await self._batch_capacity.wait_for(
                lambda: (
                    self.pending_batch.size() < self.batch_size
                    or self._shutdown_event.is_set()
                    or self._fatal_error is not None
                )
            )
            if self._fatal_error is not None:
                raise self._fatal_error
            if self._shutdown_event.is_set():
                raise RuntimeError("Telemetry writer is stopping")
            self.pending_batch.add_item(item)
            self.total_records_received += 1
            pending_size = self.pending_batch.size()

        if pending_size >= self.batch_size:
            self._batch_ready_event.set()

    async def write_items(self, items: Sequence[CollectionWriteItem]) -> None:
        for item in items:
            await self.write_item(item)

    async def _trigger_batch_processing(self) -> None:
        if self.processing_batches:
            batch_id = next(iter(self.processing_batches))
        else:
            async with self._batch_capacity:
                if self.pending_batch.size() == 0:
                    return
                self._next_batch_id += 1
                batch_id = f"batch_{self._next_batch_id}"
                self.processing_batches[batch_id] = self.pending_batch
                self.pending_batch = WriteBatch()
                self._batch_capacity.notify_all()
        await self._process_batch_with_retry(batch_id)

    async def _writer_loop(self) -> None:
        try:
            while (
                not self._shutdown_event.is_set()
                or self.pending_batch.size()
                or self.processing_batches
            ):
                if not self.processing_batches and not self._shutdown_event.is_set():
                    with suppress(TimeoutError):
                        await asyncio.wait_for(
                            self._batch_ready_event.wait(), timeout=self.batch_timeout
                        )
                self._batch_ready_event.clear()
                await self._trigger_batch_processing()
                if self.processing_batches:
                    await asyncio.sleep(
                        self.get_jittered_backoff_delay(self.max_retries)
                    )
                elif self.pending_batch.size():
                    self._batch_ready_event.set()
        except WorkerOwnershipLost as exc:
            self._fatal_error = exc
            raise
        finally:
            self._shutdown_event.set()
            async with self._batch_capacity:
                self._batch_capacity.notify_all()

    async def _process_batch_with_retry(self, batch_id: str) -> None:
        batch = self.processing_batches.get(batch_id)
        if not batch:
            return

        max_attempts = self.max_retries + 1
        batch_size = batch.size()

        for attempt in range(max_attempts):
            try:
                batch.status = (
                    WriteStatus.PROCESSING if attempt == 0 else WriteStatus.RETRYING
                )

                if attempt > 0:
                    delay = self.get_jittered_backoff_delay(attempt - 1)
                    logger.warning(
                        "event=telemetry_writer.batch_retry batch_id=%s batch_size=%s "
                        "attempt=%s max_attempts=%s delay_s=%.3f",
                        batch_id,
                        batch_size,
                        attempt + 1,
                        max_attempts,
                        delay,
                        extra={
                            **self._log_context,
                            "batch_id": batch_id,
                            "batch_size": batch_size,
                            "retry_count": attempt,
                            "delay": delay,
                        },
                    )
                    await asyncio.sleep(delay)

                success = await self._persist_owned_batch(batch)
                if success:
                    self.processing_batches.pop(batch_id, None)
                    return

            except WorkerOwnershipLost:
                raise
            except Exception as exc:
                logger.error(
                    "event=telemetry_writer.batch_attempt_failed batch_id=%s "
                    "batch_size=%s attempt=%s error=%s",
                    batch_id,
                    batch_size,
                    attempt + 1,
                    exc,
                    extra={
                        **self._log_context,
                        "batch_id": batch_id,
                        "batch_size": batch_size,
                        "attempt": attempt + 1,
                        "error": safe_error_text(exc),
                    },
                    exc_info=True,
                )
                batch.last_error = safe_error_text(exc)

        batch.status = WriteStatus.FAILED
        if not batch.failure_counted:
            self.total_records_failed += batch.size()
            self.total_batches_failed += 1
            batch.failure_counted = True

        logger.error(
            "event=telemetry_writer.batch_failed batch_id=%s batch_size=%s attempts=%s",
            batch_id,
            batch_size,
            max_attempts,
            extra={
                **self._log_context,
                "batch_id": batch_id,
                "batch_size": batch_size,
                "last_error": batch.last_error,
                "reading_ids": sorted(batch.reading_ids()),
            },
        )

    async def _persist_owned_batch(self, batch: WriteBatch) -> bool:
        """Isolate permanently invalid rows while retaining unfinished items."""
        if not batch.isolate_records:
            try:
                return await self._process_batch(batch)
            except PermanentRecordError:
                batch.isolate_records = True

        while batch.items:
            item = batch.items[0]
            try:
                if not await self._process_batch(WriteBatch(items=[item])):
                    return False
            except PermanentRecordError as error:
                self.total_records_rejected += 1
                if self._on_rejected is not None:
                    self._on_rejected(item)
                logger.error(
                    "event=telemetry_writer.record_rejected reading_id=%s "
                    "received_at=%s error=%s",
                    item.reading_id,
                    item.received_at,
                    error,
                    extra=self._log_context,
                )
            del batch.items[0]
        return True

    async def _execute_atomic_commit(
        self,
        telemetry_rows: list[dict[str, object]],
        state_rows: list[dict[str, object]],
    ) -> int:
        async with self._session_factory() as session:
            try:
                if self.ownership is not None:
                    await self.ownership.fence(session)
                records_written = 0
                if telemetry_rows:
                    # Log positions are taken under this lock until commit.
                    await session.execute(
                        text("SELECT pg_advisory_xact_lock(:key)"),
                        {"key": TELEMETRY_LOG_LOCK},
                    )
                    stmt = insert(Telemetry).values(telemetry_rows)
                    stmt = stmt.on_conflict_do_nothing(
                        index_elements=["reading_id", "timestamp"]
                    )
                    insert_result = cast(CursorResult[Any], await session.execute(stmt))
                    rowcount = insert_result.rowcount
                    records_written = (
                        len(telemetry_rows)
                        if rowcount is None or rowcount < 0
                        else int(rowcount)
                    )
                if state_rows:
                    state_stmt = insert(CollectionState).values(state_rows)
                    state_stmt = state_stmt.on_conflict_do_update(
                        index_elements=["reading_id"],
                        set_={
                            key: getattr(state_stmt.excluded, key)
                            for key in ("value", "received_at", "is_snapshot")
                        },
                        where=state_stmt.excluded.received_at
                        >= CollectionState.received_at,
                    )
                    await session.execute(state_stmt)
                await session.commit()
                return records_written
            except Exception:
                await session.rollback()
                raise

    def _record_batch_metrics(
        self, batch: WriteBatch, records_written: int, start_time: float
    ) -> None:
        self.last_successful_write_at = datetime.now(UTC)
        self.total_records_written += records_written
        self.total_batches_processed += 1

        write_latency = time.time() - start_time
        self.write_latency_sum += write_latency
        self.write_latency_count += 1

        if self._on_committed is not None:
            self._on_committed(list(batch.items))

        if self.total_batches_processed % 10 == 0 or write_latency > 1.0:
            extra_data = {
                **self._log_context,
                "batch_size": records_written,
                "write_latency": write_latency,
                "total_batches": self.total_batches_processed,
                "total_records": self.total_records_written,
                "avg_latency": self.write_latency_sum / self.write_latency_count,
                "reading_count": len(batch.reading_ids()),
            }
            if write_latency <= 1.0:
                logger.debug(
                    "event=telemetry_writer.batch_processed batch_size=%s "
                    "write_latency_s=%.3f",
                    records_written,
                    write_latency,
                    extra=extra_data,
                )
            else:
                logger.warning(
                    "event=telemetry_writer.batch_slow batch_size=%s "
                    "write_latency_s=%.3f",
                    records_written,
                    write_latency,
                    extra=extra_data,
                )
        log_performance("telemetry_batch_write", start_time, logger)

    async def _process_batch(self, batch: WriteBatch) -> bool:
        """Atomically persist telemetry rows and collection_state in one transaction."""
        batch_size = batch.size()
        if batch_size == 0:
            return True

        start_time = time.time()
        telemetry_rows = [
            item.telemetry.to_dict()
            for item in batch.items
            if item.telemetry is not None
        ]
        # Collapse state updates per reading_id to the latest timestamp so one
        # INSERT ... ON CONFLICT DO UPDATE never hits the same PK twice.
        states_by_reading: dict[str, CollectionStateUpdate] = {}
        for item in batch.items:
            previous = states_by_reading.get(item.state.reading_id)
            if previous is None or item.state.received_at >= previous.received_at:
                states_by_reading[item.state.reading_id] = item.state
        state_rows = [state.to_dict() for state in states_by_reading.values()]

        try:
            records_written = await self._execute_atomic_commit(
                telemetry_rows, state_rows
            )
            self._record_batch_metrics(batch, records_written, start_time)
            return True

        except WorkerOwnershipLost:
            raise
        except SQLAlchemyError as exc:
            if _is_permanent_record_error(exc):
                raise PermanentRecordError(safe_error_text(exc)) from exc
            logger.error(
                "event=telemetry_writer.batch_db_error batch_size=%s error=%s",
                batch_size,
                exc,
                extra={
                    **self._log_context,
                    "batch_size": batch_size,
                    "error": safe_error_text(exc),
                },
                exc_info=True,
            )
            return False
        except Exception as exc:
            logger.error(
                "event=telemetry_writer.batch_unexpected_error batch_size=%s error=%s",
                batch_size,
                exc,
                extra={
                    **self._log_context,
                    "batch_size": batch_size,
                    "error": safe_error_text(exc),
                },
                exc_info=True,
            )
            return False

    async def _health_monitor_loop(self) -> None:
        try:
            while not self._shutdown_event.is_set():
                await asyncio.sleep(self.health_monitor_interval)
                metrics = self.get_performance_metrics()
                health = self.get_health_status()
                healthy = health.status == HealthStatus.HEALTHY
                if not healthy or self.total_batches_processed % 100 == 0:
                    logger.log(
                        logging.INFO if healthy else logging.WARNING,
                        f"Telemetry writer health check: {health.status}",
                        extra={
                            **self._log_context,
                            "health_status": health,
                            "performance_metrics": metrics,
                        },
                    )
        except asyncio.CancelledError:
            logger.debug(
                "event=telemetry_writer.health_monitor_cancelled",
                extra=self._log_context,
            )
        except Exception as exc:
            logger.error(
                "event=telemetry_writer.health_monitor_failed error=%s",
                exc,
                extra=self._log_context,
                exc_info=True,
            )

    def get_performance_metrics(self) -> WriterPerformanceMetrics:
        avg_latency = (
            self.write_latency_sum / self.write_latency_count
            if self.write_latency_count > 0
            else 0.0
        )
        total_batches = self.total_batches_processed + self.total_batches_failed
        success_rate = (
            (self.total_batches_processed / total_batches) * 100
            if total_batches > 0
            else 100.0
        )
        return WriterPerformanceMetrics(
            total_records_received=self.total_records_received,
            total_records_written=self.total_records_written,
            total_records_failed=self.total_records_failed,
            total_records_rejected=self.total_records_rejected,
            total_batches_processed=self.total_batches_processed,
            total_batches_failed=self.total_batches_failed,
            batch_success_rate=round(success_rate, 2),
            average_write_latency=round(avg_latency, 3),
            pending_batch_size=self.pending_batch.size(),
            processing_batches_count=len(self.processing_batches),
            failed_batches_count=sum(
                batch.status is WriteStatus.FAILED
                for batch in self.processing_batches.values()
            ),
        )

    def get_health_status(self) -> WriterHealthStatus:
        metrics = self.get_performance_metrics()
        status = HealthStatus.HEALTHY
        if metrics.batch_success_rate < 95:
            status = HealthStatus.UNHEALTHY
        elif metrics.batch_success_rate < 98:
            status = HealthStatus.DEGRADED
        if metrics.average_write_latency > 5.0:
            status = HealthStatus.UNHEALTHY
        elif (
            metrics.average_write_latency > 2.0 and status is not HealthStatus.UNHEALTHY
        ):
            status = HealthStatus.DEGRADED
        return WriterHealthStatus(status=status, performance=metrics)
