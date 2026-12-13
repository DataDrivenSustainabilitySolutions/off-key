"""A pool replica's metrics: occupancy, lease health and why children ended."""

from types import SimpleNamespace

import pytest
from off_key_mqtt_radar.pool import worker as pool_worker
from off_key_mqtt_radar.pool.metrics import PoolCollector
from off_key_mqtt_radar.pool.worker import Child, PoolOptions, RadarPool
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
