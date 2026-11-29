"""Run records shared by pipeline activation and release."""

from off_key_core.db.pipelines import PipelineRun
from sqlalchemy import select


async def service_run(session, service_id: str) -> PipelineRun:
    """The run a monitor was started with."""
    run = await session.scalar(
        select(PipelineRun).where(PipelineRun.service_id == service_id)
    )
    if run is None:
        raise RuntimeError(f"Monitor {service_id} has no pipeline run")
    return run
