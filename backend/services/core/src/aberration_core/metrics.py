"""What core reports to Prometheus, and what its readiness probe checks.

Collection counters are read from the running collector when Prometheus scrapes.
Database facts (size, connections, WAL archiving) and each running monitor's
heartbeat and log lag come from a :class:`DatabaseProbe` that queries every 30
seconds, so a scrape never waits for the database.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from off_key_core.config.logs import logger
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

PROBE_INTERVAL_SECONDS = 30.0
# A probe the database has not answered by then counts as failed.
PROBE_TIMEOUT_SECONDS = 10.0
# Failed runs stop their monitor within a minute, so the stage alone loses them.
RECENT_FAILURE_MINUTES = 15
# Readiness fails once the database has not answered for this many probes.
PROBE_FAILURES_BEFORE_UNREADY = 2

_DATABASE = text("""
    SELECT
        pg_database_size(current_database()) AS size_bytes,
        (SELECT count(*) FROM pg_stat_activity
         WHERE backend_type = 'client backend') AS connections,
        current_setting('max_connections')::int AS max_connections,
        current_setting('archive_mode') <> 'off' AS archiving,
        a.archived_count,
        a.failed_count,
        extract(epoch FROM a.last_archived_time)::float8 AS last_archived_at,
        extract(epoch FROM a.last_failed_time)::float8 AS last_failed_at,
        (SELECT count(*) FROM monitoring_pipeline_runs
         WHERE status = 'failed'
           AND ended_at > now() - make_interval(mins => :recent_minutes)
        ) AS recently_failed_runs
    FROM pg_stat_archiver a
""")

_MONITORS = text("""
    SELECT
        id,
        operational_stage AS stage,
        CASE WHEN jsonb_typeof(operational_status -> 'log_lag_seconds') = 'number'
             THEN (operational_status ->> 'log_lag_seconds')::float8
        END AS log_lag_seconds,
        extract(epoch FROM now() - operational_updated_at)::float8 AS heartbeat_age
    FROM services
    WHERE desired_state = 'running'
    ORDER BY id
""")


@dataclass(frozen=True)
class MonitorSample:
    id: str
    stage: str
    heartbeat_age_seconds: float | None
    log_lag_seconds: float | None


@dataclass(frozen=True)
class DatabaseSample:
    size_bytes: int
    connections: int
    max_connections: int
    archiving: bool
    archived_count: int
    failed_count: int
    last_archived_at: float | None
    last_failed_at: float | None
    monitors: tuple[MonitorSample, ...]
    taken_at: float
    recently_failed_runs: int = 0


class DatabaseProbe:
    """Ask the database for its health every ``interval`` seconds."""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        *,
        interval: float = PROBE_INTERVAL_SECONDS,
        timeout: float = PROBE_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.session_factory = session_factory
        self.interval = interval
        self.timeout = timeout
        self.clock = clock
        self.sample: DatabaseSample | None = None
        self.failures = 0
        self.attempts = 0
        self._task: asyncio.Task[None] | None = None

    @property
    def reachable(self) -> bool:
        return self.failures < PROBE_FAILURES_BEFORE_UNREADY

    async def probe_once(self) -> DatabaseSample:
        async with self.session_factory() as session:
            database = (
                await session.execute(
                    _DATABASE, {"recent_minutes": RECENT_FAILURE_MINUTES}
                )
            ).one()
            monitors = (await session.execute(_MONITORS)).all()
        return DatabaseSample(
            size_bytes=int(database.size_bytes),
            connections=int(database.connections),
            max_connections=int(database.max_connections),
            archiving=bool(database.archiving),
            archived_count=int(database.archived_count),
            failed_count=int(database.failed_count),
            last_archived_at=database.last_archived_at,
            last_failed_at=database.last_failed_at,
            monitors=tuple(
                MonitorSample(
                    id=row.id,
                    stage=row.stage,
                    heartbeat_age_seconds=row.heartbeat_age,
                    log_lag_seconds=row.log_lag_seconds,
                )
                for row in monitors
            ),
            taken_at=self.clock(),
            recently_failed_runs=int(database.recently_failed_runs),
        )

    async def refresh(self) -> None:
        self.attempts += 1
        try:
            self.sample = await asyncio.wait_for(self.probe_once(), self.timeout)
        except Exception as error:
            self.failures += 1
            logger.warning(
                "event=database_probe.failed failures=%d error=%s",
                self.failures,
                type(error).__name__,
            )
            return
        self.failures = 0

    async def _run(self) -> None:
        while True:
            await self.refresh()
            await asyncio.sleep(self.interval)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="database-probe")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None


def readiness_problems(app: FastAPI) -> list[str]:
    """Why this process should not receive work now; empty when it is ready."""
    state = app.state
    if not getattr(state, "ready", False):
        return ["starting"]
    problems = []
    probe: DatabaseProbe | None = getattr(state, "database_probe", None)
    if probe is not None and not probe.reachable:
        problems.append("database_unreachable")
    collector = getattr(state, "system_collector", None)
    if collector is not None:
        if collector.task is not None and collector.task.done():
            problems.append("collector_stopped")
        if collector.writer.fatal_error is not None:
            problems.append("telemetry_writer_failed")
    return problems


_COLLECTION_COUNTERS = {
    "received": "Source messages the collector received.",
    "accepted": "Readings the collector admitted for writing.",
    "invalid": "Messages or payloads the collector could not decode.",
    "overload_dropped": "Readings dropped because the admission queue was full.",
    "coverage_gaps": "Gaps recorded in a reading's coverage.",
}


class CoreCollector(Collector):
    """Read collection, connection pool and probe state when Prometheus scrapes."""

    def __init__(self, app: FastAPI, *, pool: Callable[[], Any]) -> None:
        self.app = app
        self.pool = pool

    def collect(self) -> Iterator[Metric]:
        state = self.app.state
        yield GaugeMetricFamily(
            "aberration_core_ready",
            "1 while core's readiness probe answers ready.",
            value=int(not readiness_problems(self.app)),
        )
        collector = getattr(state, "system_collector", None)
        if collector is not None:
            yield from self._collection(collector)
        yield from self._pool()
        probe: DatabaseProbe | None = getattr(state, "database_probe", None)
        if probe is not None:
            yield from self._probe(probe)

    @staticmethod
    def _collection(collector: Any) -> Iterator[Metric]:
        counters = collector.buffer.metrics()
        for key, help_text in _COLLECTION_COUNTERS.items():
            yield CounterMetricFamily(
                f"aberration_collection_{key}", help_text, value=counters.get(key, 0)
            )
        writer = collector.writer
        yield CounterMetricFamily(
            "aberration_collection_admission_dropped",
            "Source messages the collector refused: too large, not UTF-8, "
            "or not admitted by the buffer.",
            value=collector.dropped,
        )
        yield CounterMetricFamily(
            "aberration_collection_written",
            "Readings committed to the telemetry log.",
            value=writer.total_records_written,
        )
        yield CounterMetricFamily(
            "aberration_collection_write_rejected",
            "Readings the database refused permanently.",
            value=writer.total_records_rejected,
        )
        yield CounterMetricFamily(
            "aberration_collection_write_failed_batches",
            "Write batches that failed after every retry.",
            value=writer.total_batches_failed,
        )
        yield GaugeMetricFamily(
            "aberration_collection_writer_queue",
            "Readings waiting for the database writer.",
            value=writer.queued_records,
        )
        yield GaugeMetricFamily(
            "aberration_collection_writer_capacity",
            "Readings the writer holds before it applies backpressure.",
            value=writer.queue_capacity,
        )
        yield GaugeMetricFamily(
            "aberration_collection_writer_retrying",
            "1 while a write batch is being retried.",
            value=int(writer.is_retrying),
        )
        yield GaugeMetricFamily(
            "aberration_collection_owner",
            "1 while this process holds the collection lease.",
            value=int(collector.ownership is not None),
        )
        last = writer.last_successful_write_at
        if last is not None:
            yield GaugeMetricFamily(
                "aberration_collection_last_write_timestamp_seconds",
                "Time of the last committed telemetry batch.",
                value=last.timestamp(),
            )

    def _pool(self) -> Iterator[Metric]:
        pool = self.pool()
        yield GaugeMetricFamily(
            "aberration_database_pool_size",
            "Connections core keeps open to the database.",
            value=pool.size(),
        )
        yield GaugeMetricFamily(
            "aberration_database_pool_checked_out",
            "Connections in use by a request or background task.",
            value=pool.checkedout(),
        )

    @staticmethod
    def _probe(probe: DatabaseProbe) -> Iterator[Metric]:
        yield GaugeMetricFamily(
            "aberration_database_probe_failures",
            "Probes in a row the database did not answer.",
            value=probe.failures,
        )
        sample = probe.sample
        if sample is None:
            return
        yield GaugeMetricFamily(
            "aberration_database_probe_timestamp_seconds",
            "Time of the last answered database probe.",
            value=sample.taken_at,
        )
        yield GaugeMetricFamily(
            "aberration_database_size_bytes",
            "Size of the application database on disk.",
            value=sample.size_bytes,
        )
        yield GaugeMetricFamily(
            "aberration_database_connections",
            "Client connections to the database server.",
            value=sample.connections,
        )
        yield GaugeMetricFamily(
            "aberration_database_max_connections",
            "Connections the database server accepts.",
            value=sample.max_connections,
        )
        yield GaugeMetricFamily(
            "aberration_database_wal_archiving",
            "1 when the database archives its write-ahead log.",
            value=int(sample.archiving),
        )
        yield CounterMetricFamily(
            "aberration_database_wal_archived",
            "WAL segments archived since the database started its statistics.",
            value=sample.archived_count,
        )
        yield CounterMetricFamily(
            "aberration_database_wal_archive_failures",
            "Failed attempts to archive a WAL segment.",
            value=sample.failed_count,
        )
        if sample.last_archived_at is not None:
            yield GaugeMetricFamily(
                "aberration_database_wal_last_archived_timestamp_seconds",
                "Time the last WAL segment was archived.",
                value=sample.last_archived_at,
            )
        yield GaugeMetricFamily(
            "aberration_monitor_runs_failed_recently",
            f"Monitor runs that failed in the last {RECENT_FAILURE_MINUTES} minutes.",
            value=sample.recently_failed_runs,
        )
        stages = GaugeMetricFamily(
            "aberration_monitors",
            "Running monitors by the stage they report.",
            labels=["stage"],
        )
        counts: dict[str, int] = {}
        for monitor in sample.monitors:
            counts[monitor.stage] = counts.get(monitor.stage, 0) + 1
        for stage, count in sorted(counts.items()):
            stages.add_metric([stage], count)
        yield stages
        heartbeat = GaugeMetricFamily(
            "aberration_monitor_heartbeat_age_seconds",
            "Seconds since a running monitor last reported.",
            labels=["monitor"],
        )
        lag = GaugeMetricFamily(
            "aberration_monitor_log_lag_seconds",
            "How far a monitor's reading of the telemetry log trails its "
            "newest row; 0 when it has caught up.",
            labels=["monitor"],
        )
        for monitor in sample.monitors:
            if monitor.heartbeat_age_seconds is not None:
                heartbeat.add_metric([monitor.id], monitor.heartbeat_age_seconds)
            if monitor.log_lag_seconds is not None:
                lag.add_metric([monitor.id], monitor.log_lag_seconds)
        yield heartbeat
        yield lag
