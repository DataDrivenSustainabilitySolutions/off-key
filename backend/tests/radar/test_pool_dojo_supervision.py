"""Supervision tests for optional co-located Dojo workers inside RadarPool."""

from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock

import pytest
from off_key_mqtt_radar.pool.settings import RadarPoolSettings
from off_key_mqtt_radar.pool.worker import PoolOptions, RadarPool
from pydantic import ValidationError


def _pool_options(dojo_workers: int = 0, restart_backoff: float = 0.05) -> PoolOptions:
    return PoolOptions(
        worker_id="test-pool",
        runtime="off-key-mqtt-radar:test",
        capacity=4,
        poll_seconds=0.05,
        lease_seconds=10.0,
        stop_timeout_seconds=2.0,
        restart_backoff_seconds=restart_backoff,
        max_restarts=3,
        restart_window_seconds=60.0,
        dojo_workers=dojo_workers,
    )


def test_radar_pool_dojo_workers_setting_defaults_and_bounds():
    default = RadarPoolSettings(RADAR_POOL_RUNTIME="off-key-mqtt-radar:latest")
    assert default.RADAR_POOL_DOJO_WORKERS == 0
    assert default.options().dojo_workers == 0

    enabled = RadarPoolSettings(
        RADAR_POOL_RUNTIME="off-key-mqtt-radar:latest",
        RADAR_POOL_DOJO_WORKERS=1,
    )
    assert enabled.options().dojo_workers == 1

    with pytest.raises(ValidationError):
        RadarPoolSettings(
            RADAR_POOL_RUNTIME="off-key-mqtt-radar:latest",
            RADAR_POOL_DOJO_WORKERS=-1,
        )
    with pytest.raises(ValidationError):
        RadarPoolSettings(
            RADAR_POOL_RUNTIME="off-key-mqtt-radar:latest",
            RADAR_POOL_DOJO_WORKERS=5,
        )


@pytest.mark.asyncio
async def test_pool_spawns_no_dojo_children_when_disabled():
    engine = AsyncMock()
    pool = RadarPool(engine, _pool_options(dojo_workers=0), lambda: False)
    await pool.ensure_dojo_workers()
    assert pool.dojo_children == []
    await pool.stop_dojo_workers()
    assert pool.dojo_children == []


@pytest.mark.asyncio
async def test_pool_supervises_restarts_and_drains_dojo_children():
    engine = AsyncMock()
    launches: list[str] = []

    def command(module: str) -> list[str]:
        launches.append(module)
        if len(launches) == 1:
            return [sys.executable, "-c", "import sys; sys.exit(1)"]
        return [
            sys.executable,
            "-c",
            "import signal, sys, time; "
            "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
            "time.sleep(30)",
        ]

    pool = RadarPool(
        engine,
        _pool_options(dojo_workers=1, restart_backoff=0.02),
        lambda: False,
        command=command,
    )
    try:
        await pool.ensure_dojo_workers()
        assert launches == ["off_key_mqtt_radar.dojo"]
        assert len(pool.dojo_children) == 1
        first = pool.dojo_children[0]
        await asyncio.wait_for(first.wait(), timeout=5.0)

        # First call after crash reaps and schedules backoff; after backoff it respawns.
        await pool.ensure_dojo_workers()
        assert pool.dojo_children == []
        await asyncio.sleep(0.05)
        await pool.ensure_dojo_workers()
        assert len(launches) == 2
        assert len(pool.dojo_children) == 1
        second = pool.dojo_children[0]
        assert second.returncode is None
    finally:
        await pool.stop_dojo_workers()

    assert pool.dojo_children == []
    assert second.returncode is not None
