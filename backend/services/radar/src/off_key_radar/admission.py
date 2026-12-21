"""Fence a delayed start against the monitor row's durable intent."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .database_status import TERMINAL_RUN

MONITOR_INTENT = text(
    "SELECT desired_state, lifecycle_version, stop_requested_at, "
    "(operational_stage = 'failed' OR EXISTS (SELECT 1 FROM monitoring_pipeline_runs "
    f"WHERE monitoring_pipeline_runs.service_id = services.id AND {TERMINAL_RUN})) "
    "AS execution_failed FROM services WHERE id = :service_id"
)


async def require_monitor_admission(
    service_id: str,
    lifecycle_version: int | None,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> None:
    """Fail closed before a pool child starts its detector or reads the log.

    A run outside the pool has no generation and is not fenced.
    """
    if lifecycle_version is None:
        return
    if session_factory is None:
        from .database import get_radar_async_session_factory

        session_factory = get_radar_async_session_factory()
    async with session_factory() as session:
        row = (
            await session.execute(MONITOR_INTENT, {"service_id": service_id})
        ).first()
    if (
        row is None
        or row.desired_state != "running"
        or row.lifecycle_version != lifecycle_version
        or row.stop_requested_at is not None
        or row.execution_failed
    ):
        raise RuntimeError("RADAR workload no longer owns a running monitor intent")
