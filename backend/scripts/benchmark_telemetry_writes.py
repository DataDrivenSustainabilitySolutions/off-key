"""Measure the telemetry write ceiling that TELEMETRY_LOG_LOCK sets.

Every telemetry write, pulled or pushed, holds one PostgreSQL advisory lock from
its insert to its commit, so writes commit one at a time. This measures how many
rows per second that allows, and how long a collector batch waits while large
push batches hold the lock.

Run it against a disposable PostgreSQL server you own, for example the local
stack's TimescaleDB:

    uv run --project backend python backend/scripts/benchmark_telemetry_writes.py \\
        --server postgresql://postgres:postgres@127.0.0.1:5432/postgres

It creates a scratch database, writes into it for a few seconds per scenario
and drops it again. ``--plain-postgres`` creates only the two written tables,
without TimescaleDB, for a rough number on a server that lacks the extension.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from off_key_core.db.models import CollectionState, Telemetry
from off_key_core.db.schema import bootstrap_schema
from off_key_domain.services.collection.samples import Sample
from off_key_domain.services.collection.sink import TelemetrySink
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine


def _scratch_database(server: URL, plain: bool) -> URL:
    name = "offkey_write_bench_" + uuid4().hex[:12]
    admin = create_engine(server.set(drivername="postgresql+psycopg2"))
    with admin.execution_options(isolation_level="AUTOCOMMIT").connect() as c:
        c.exec_driver_sql(f'CREATE DATABASE "{name}"')
    admin.dispose()
    scratch = server.set(drivername="postgresql+psycopg2", database=name)
    engine = create_engine(scratch)
    with engine.begin() as connection:
        if plain:
            connection.exec_driver_sql(
                "CREATE FUNCTION create_hypertable(text, text) RETURNS void "
                "LANGUAGE sql AS ''"
            )
            Telemetry.__table__.create(connection)
            CollectionState.__table__.create(connection)
        else:
            bootstrap_schema(connection)
    engine.dispose()
    return scratch


def _drop(server: URL, scratch: URL) -> None:
    admin = create_engine(server.set(drivername="postgresql+psycopg2"))
    with admin.execution_options(isolation_level="AUTOCOMMIT").connect() as c:
        c.exec_driver_sql(f'DROP DATABASE "{scratch.database}" WITH (FORCE)')
    admin.dispose()


class Clock:
    """Hands out distinct event times so every sample is stored."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC) - timedelta(minutes=30)

    def batch(self, reading: str, size: int) -> list[Sample]:
        samples = []
        for index in range(size):
            self.now += timedelta(microseconds=1)
            samples.append(Sample(reading, float(index), self.now, self.now))
        return samples


async def _commit(engine: AsyncEngine, samples: list[Sample]) -> float:
    started = time.perf_counter()
    async with AsyncSession(engine) as session:
        await TelemetrySink.write_in_transaction(session, samples)
        await session.commit()
    return time.perf_counter() - started


async def _writer(engine, clock, reading, size, until, latencies) -> int:
    rows = 0
    while time.perf_counter() < until:
        latencies.append(await _commit(engine, clock.batch(reading, size)))
        rows += size
    return rows


async def _collector(engine, clock, *, rate, batch, until, latencies, backlog):
    """Commit what a source sending ``rate`` rows a second has queued, ``batch``
    rows at a time, as the collector's writer does."""
    queued = 0.0
    rows = 0
    last = time.perf_counter()
    while time.perf_counter() < until:
        now = time.perf_counter()
        queued += (now - last) * rate
        last = now
        backlog.append(queued)
        size = min(int(queued), batch)
        if size == 0:
            await asyncio.sleep(0.01)
            continue
        latencies.append(await _commit(engine, clock.batch("collector", size)))
        queued -= size
        rows += size
    return rows


def _milliseconds(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values)
    return {
        "p50_ms": round(statistics.median(ordered) * 1000, 1),
        "p99_ms": round(
            ordered[min(len(ordered) - 1, len(ordered) * 99 // 100)] * 1000, 1
        ),
        "max_ms": round(ordered[-1] * 1000, 1),
    }


async def _scenario(engine, *, seconds, rate, collector_batch, pushers, push_batch):
    clock = Clock()
    until = time.perf_counter() + seconds
    collector: list[float] = []
    backlog: list[float] = []
    pushes: list[float] = []
    tasks = [
        _collector(
            engine,
            clock,
            rate=rate,
            batch=collector_batch,
            until=until,
            latencies=collector,
            backlog=backlog,
        )
    ]
    tasks += [
        _writer(engine, clock, f"push-{index}", push_batch, until, pushes)
        for index in range(pushers)
    ]
    started = time.perf_counter()
    written = await asyncio.gather(*tasks)
    elapsed = time.perf_counter() - started
    return {
        "pushers": pushers,
        "push_batch": push_batch,
        "collector_rate": rate,
        "collector_batch": collector_batch,
        "rows_per_second": round(sum(written) / elapsed),
        "collector_rows_per_second": round(written[0] / elapsed),
        "collector_max_backlog": round(max(backlog, default=0)),
        "collector_commit": _milliseconds(collector),
        "push_commit": _milliseconds(pushes),
    }


async def _run(scratch: URL, seconds: float, rate: int) -> list[dict]:
    engine = create_async_engine(
        scratch.set(drivername="postgresql+asyncpg"), pool_size=16
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(text("SELECT 1"))
        return [
            await _scenario(
                engine,
                seconds=seconds,
                rate=rate,
                collector_batch=collector_batch,
                pushers=pushers,
                push_batch=push_batch,
            )
            for collector_batch in (100, 5000)
            for pushers, push_batch in ((0, 0), (1, 5000), (4, 5000))
        ]
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--server", required=True, help="admin URL of a disposable server"
    )
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument(
        "--rate", type=int, default=1000, help="rows a second the collector receives"
    )
    parser.add_argument("--plain-postgres", action="store_true")
    args = parser.parse_args()
    server = make_url(args.server)
    scratch = _scratch_database(server, args.plain_postgres)
    try:
        results = asyncio.run(_run(scratch, args.seconds, args.rate))
    finally:
        _drop(server, scratch)
    print(
        json.dumps(
            {
                "machine": {
                    "cpus": os.cpu_count(),
                    "python": platform.python_version(),
                },
                "timescaledb": not args.plain_postgres,
                "scenarios": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
