"""TDD tests for PR 3 RADAR pool reserved preflight capacity."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from off_key_mqtt_radar.pool.settings import RadarPoolSettings
from off_key_mqtt_radar.pool.worker import Child, PoolOptions, RadarPool


def _fake_child(workload_id: str, kind: str) -> Child:
    proc = SimpleNamespace(returncode=None, pid=12345)
    return Child(
        id=workload_id,
        kind=kind,
        restart=kind == "monitor",
        attempt=1,
        memory_limit_bytes=None,
        process=proc,  # type: ignore[arg-type]
    )


def _fake_row(workload_id: str, kind: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=workload_id,
        kind=kind,
        module="off_key_mqtt_radar.preflight"
        if kind == "preflight"
        else "off_key_mqtt_radar",
        launch="{}",
        memory_limit_bytes=None,
        restart=kind == "monitor",
        attempts=1,
        previous_state="pending",
        previous_worker=None,
    )


@pytest.mark.asyncio
async def test_pool_claims_preflight_even_when_monitor_capacity_is_full():
    """Full monitor slots must not starve preflight jobs; reserved preflight slots claim them."""
    executed: list[dict] = []

    class _Conn:
        async def execute(self, stmt, params):
            executed.append(dict(params))
            if params["kinds"] == ["preflight"]:
                return SimpleNamespace(all=lambda: [_fake_row("pf-1", "preflight")])
            return SimpleNamespace(all=lambda: [])

    class _Engine:
        @asynccontextmanager
        async def begin(self):
            yield _Conn()

    options = PoolOptions(
        worker_id="w-1",
        runtime="radar:test",
        capacity=2,
        preflight_capacity=2,
        poll_seconds=2.0,
        lease_seconds=30.0,
        stop_timeout_seconds=10.0,
        restart_backoff_seconds=5.0,
        max_restarts=5,
        restart_window_seconds=900.0,
    )
    pool = RadarPool(_Engine(), options, lambda: False)  # type: ignore[arg-type]
    # Fill all 2 monitor slots completely.
    pool.children["mon-1"] = _fake_child("mon-1", "monitor")
    pool.children["mon-2"] = _fake_child("mon-2", "monitor")

    started: list[str] = []

    async def fake_start(row):
        started.append(row.id)
        pool.children[row.id] = _fake_child(row.id, row.kind)

    pool.start = fake_start  # type: ignore[method-assign]
    await pool.claim()

    assert started == ["pf-1"]
    # Must NOT have attempted to claim any additional monitor workload.
    assert all(call["kinds"] != ["monitor"] for call in executed)
    assert any(
        call["kinds"] == ["preflight"] and call["limit"] == 2 for call in executed
    )


@pytest.mark.asyncio
async def test_preflight_only_replica_uses_full_capacity():
    """Release preflight-only replicas (kinds=('preflight',)) keep full concurrency."""
    executed: list[dict] = []

    class _Conn:
        async def execute(self, stmt, params):
            executed.append(dict(params))
            return SimpleNamespace(all=lambda: [])

    class _Engine:
        @asynccontextmanager
        async def begin(self):
            yield _Conn()

    options = PoolOptions(
        worker_id="w-pf",
        runtime="radar:target",
        capacity=6,
        preflight_capacity=2,
        kinds=("preflight",),
        poll_seconds=2.0,
        lease_seconds=30.0,
        stop_timeout_seconds=10.0,
        restart_backoff_seconds=5.0,
        max_restarts=5,
        restart_window_seconds=900.0,
    )
    pool = RadarPool(_Engine(), options, lambda: False)  # type: ignore[arg-type]
    pool.start = AsyncMock()  # type: ignore[method-assign]
    await pool.claim()

    assert len(executed) == 1
    assert executed[0]["kinds"] == ["preflight"]
    assert executed[0]["limit"] == 6


def test_pool_settings_expose_preflight_capacity(monkeypatch):
    monkeypatch.setenv("RADAR_POOL_RUNTIME", "radar:v1")
    monkeypatch.setenv("RADAR_POOL_CAPACITY", "6")
    monkeypatch.setenv("RADAR_POOL_PREFLIGHT_CAPACITY", "3")
    settings = RadarPoolSettings()
    opts = settings.options()
    assert opts.capacity == 6
    assert opts.preflight_capacity == 3
