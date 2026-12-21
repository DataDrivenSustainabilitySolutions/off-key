"""A pool replica's metrics: occupancy, lease health and why children ended."""

from types import SimpleNamespace

import pytest
from off_key_radar.pool import worker as pool_worker
from off_key_radar.pool.metrics import PoolCollector
from off_key_radar.pool.worker import Child, PoolOptions, RadarPool
from prometheus_client import CollectorRegistry, generate_latest

OPTIONS = PoolOptions(
    worker_id="w",
    runtime="image",
    capacity=8,
    poll_seconds=1,
    lease_seconds=30,
    stop_timeout_seconds=5,
    restart_backoff_seconds=5,
    max_restarts=5,
    restart_window_seconds=900,
)


def scrape(pool) -> str:
    registry = CollectorRegistry()
    registry.register(PoolCollector(pool))
    return generate_latest(registry).decode()


def child(identifier: str, kind: str = "monitor", limit: int | None = None) -> Child:
    process = SimpleNamespace(returncode=None, pid=-1, kill=lambda: None)
    return Child(
        id=identifier,
        kind=kind,
        restart=True,
        attempt=1,
        memory_limit_bytes=limit,
        process=process,  # type: ignore[arg-type]
    )


def test_a_scrape_shows_children_by_kind_capacity_and_health():
    pool = RadarPool(None, OPTIONS, lambda: False)  # type: ignore[arg-type]
    pool.children = {"a": child("a"), "b": child("b")}
    pool.healthy = True
    text = scrape(pool)
    assert 'aberration_radar_pool_children{kind="monitor"} 2.0' in text
    assert 'aberration_radar_pool_children{kind="preflight"} 0.0' in text
    assert "aberration_radar_pool_capacity 8.0" in text
    assert "aberration_radar_pool_healthy 1.0" in text
    assert "aberration_radar_pool_crashes_total 0.0" in text


@pytest.mark.asyncio
async def test_memory_kills_and_lease_losses_are_counted(monkeypatch):
    pool = RadarPool(None, OPTIONS, lambda: False)  # type: ignore[arg-type]
    pool.children = {"big": child("big", limit=100), "small": child("small")}
    monkeypatch.setattr(pool_worker, "resident_bytes", lambda pid: 200)
    await pool.watch_memory()
    assert pool.memory_kills == 1

    pool.kill_all()
    assert pool.lease_losses == 1
    assert "aberration_radar_pool_lease_losses_total 1.0" in scrape(pool)


@pytest.mark.asyncio
async def test_resident_bytes_counts_descendants_and_discard_kills_process_group():
    import asyncio
    import os
    import sys

    grandchild_code = (
        "import sys, time; "
        "buf = bytearray(24 * 1024 * 1024); "
        "buf[0::4096] = b'x' * (len(buf) // 4096); "
        "print('READY', flush=True); "
        "time.sleep(30)"
    )
    parent_code = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {grandchild_code!r}]); "
        "time.sleep(30)"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        parent_code,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None
    try:
        ready = await asyncio.wait_for(proc.stdout.readline(), timeout=5.0)
        assert ready == b"READY\n"

        rss = pool_worker.resident_bytes(proc.pid) or 0
        assert rss >= 20 * 1024 * 1024

        pool = RadarPool(None, OPTIONS, lambda: False)  # type: ignore[arg-type]
        wrapped = pool_worker.Child(
            id="tree",
            kind="monitor",
            restart=True,
            attempt=1,
            memory_limit_bytes=None,
            process=proc,
        )
        pool.children["tree"] = wrapped
        pool.discard(wrapped)
        await asyncio.wait_for(proc.wait(), timeout=5.0)
        # Parent and grandchild both hold stdout; EOF proves the grandchild died too.
        trailing = await asyncio.wait_for(proc.stdout.read(), timeout=2.0)
        assert trailing == b""
    finally:
        import contextlib

        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, 9)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=2.0)
