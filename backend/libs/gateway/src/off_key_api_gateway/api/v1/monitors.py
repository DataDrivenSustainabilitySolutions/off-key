from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from off_key_core.auth.agents import OPEN_TO_AGENTS, STARTS_SERVICES
from off_key_core.db.models import Agent, User
from off_key_core.schemas.components import (
    ComponentGraphMonitorCreate,
    ComponentGraphMonitorStarted,
)
from off_key_core.schemas.pipelines import (
    MAX_RATIONALE_TEXT,
    EndedMonitor,
    EndedMonitorData,
    MonitorDetail,
    MonitorSummary,
    PipelineWorkspace,
)
from off_key_core.schemas.radar import RadarServiceLabel
from off_key_domain.services.orchestration.ended_monitors import (
    MAX_ENDED,
    EndedMonitors,
)
from off_key_domain.services.orchestration.radar import (
    RadarOrchestrationService,
)
from pydantic import BaseModel, ConfigDict, Field

from ...providers import (
    get_component_graph_monitor_starter,
    get_ended_monitors,
    get_radar_orchestration_service,
)
from ..access import current_caller
from ..errors import DomainErrorRoute
from ..rate_limiter import limiter

router = APIRouter(route_class=DomainErrorRoute)

shared_limit_fetch = limiter.shared_limit("60/minute", scope="services")
shared_limit_execute = limiter.shared_limit("20/minute", scope="services")


class MonitorName(BaseModel):
    id: str
    display_name: str


class MonitorStopped(BaseModel):
    monitor_id: str
    status: Literal["stopped"]


@router.get("/overview", response_model=PipelineWorkspace, openapi_extra=OPEN_TO_AGENTS)
@shared_limit_fetch
async def get_monitor_overview(
    request: Request,
    selected_monitor_id: str | None = Query(default=None, max_length=100),
    service: RadarOrchestrationService = Depends(get_radar_orchestration_service),
):
    """What the Monitoring page loads: every monitor and the selected monitor id."""
    services = await service.list_radar_services()
    return PipelineWorkspace(
        services=services,
        authoring_enabled=False,
        selected_service_id=selected_monitor_id,
        pipeline_state=None,
    )


@router.get("", response_model=list[MonitorSummary], openapi_extra=OPEN_TO_AGENTS)
@shared_limit_fetch
async def list_monitors(
    request: Request,
    active: bool | None = None,
    service: RadarOrchestrationService = Depends(get_radar_orchestration_service),
):
    """Every monitor with its state, strategy and the readings it watches.

    `active=true` keeps the monitors that should run, `active=false` the
    ones stopped or being stopped or deleted.
    """
    return await service.list_radar_services(active)


@router.get("/ended", response_model=list[EndedMonitor], openapi_extra=OPEN_TO_AGENTS)
@shared_limit_fetch
async def list_ended_monitors(
    request: Request,
    limit: int = Query(default=MAX_ENDED, ge=1, le=MAX_ENDED),
    ended: EndedMonitors = Depends(get_ended_monitors),
):
    """Monitors that were stopped or deleted, the most recently ended first.

    Their results and alarms stay until retention removes them or they are
    erased with `DELETE /monitors/{monitor_id}/data`.
    """
    return await ended.recent(limit)


@router.post(
    "/component-graph",
    response_model=ComponentGraphMonitorStarted,
    status_code=201,
    openapi_extra=STARTS_SERVICES,
)
@shared_limit_execute
async def create_component_graph_monitor(
    request: Request,
    monitor: ComponentGraphMonitorCreate,
    caller: User | Agent = Depends(current_caller),
    start_component_graph=Depends(get_component_graph_monitor_starter),
):
    """Start a live or shadow monitor running a pinned `aberration.graph/1` graph.

    Live monitors require every referenced component to be built and promoted to
    `reviewed` or `live` (or present with an exact digest match in the local
    library); shadow monitors also allow `tested` components and raise no alarms.
    """
    if isinstance(caller, Agent):
        from off_key_core.auth.agents import shadow_refusal

        if refusal := shadow_refusal(starts=caller.starts, shadow=monitor.shadow):
            raise HTTPException(403, refusal)
    return await start_component_graph(monitor, caller=caller)


@router.get("/{monitor_id}", response_model=MonitorDetail, openapi_extra=OPEN_TO_AGENTS)
@shared_limit_fetch
async def get_monitor(
    request: Request,
    monitor_id: str,
    service: RadarOrchestrationService = Depends(get_radar_orchestration_service),
):
    """One monitor with the configuration it was started with."""
    detail = await service.get_radar_service(monitor_id)
    if not detail:
        raise HTTPException(404, "RADAR service not found")
    return detail


@router.patch("/{monitor_id}", response_model=MonitorName)
@shared_limit_execute
async def update_monitor(
    request: Request,
    monitor_id: str,
    change: RadarServiceLabel,
    service: RadarOrchestrationService = Depends(get_radar_orchestration_service),
):
    """Change the name a monitor is shown with. Needs `manage_monitors`."""
    if not await service.rename_radar_service(monitor_id, change.display_name):
        raise HTTPException(404, "Monitoring service not found")
    return MonitorName(id=monitor_id, display_name=change.display_name)


class MonitorStop(BaseModel):
    """Why a monitor stops, kept in its history for members to read."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_RATIONALE_TEXT,
        description="Why it stops, in one or two sentences. A key must give one.",
    )


@router.post(
    "/{monitor_id}/stop", response_model=MonitorStopped, openapi_extra=STARTS_SERVICES
)
@shared_limit_execute
async def stop_monitor(
    request: Request,
    monitor_id: str,
    stop: MonitorStop | None = None,
    caller: User | Agent = Depends(current_caller),
    service: RadarOrchestrationService = Depends(get_radar_orchestration_service),
):
    """Stop a monitor and remove its workload. Needs `manage_monitors`.

    It moves to the ended monitors with its results and alarms. A
    key that may start monitors stops the shadow monitors it started, with a
    `note` on why.
    """
    note = stop.note.strip() if stop and stop.note else None
    if not await service.stop_monitor_as(monitor_id, caller, note):
        raise HTTPException(
            404, f"RADAR service '{monitor_id}' was not found or not stopped"
        )
    return MonitorStopped(monitor_id=monitor_id, status="stopped")


@router.delete(
    "/{monitor_id}", status_code=204, response_class=Response, response_model=None
)
@shared_limit_execute
async def delete_monitor(
    request: Request,
    monitor_id: str,
    erase: bool = Query(
        default=False, description="Also erase its results, alarms and runs."
    ),
    service: RadarOrchestrationService = Depends(get_radar_orchestration_service),
):
    """Stop a monitor and delete it, releasing its readings. Needs `manage_monitors`.

    Its results and alarms stay, and it is listed under `/monitors/ended`,
    unless `erase` is set.
    """
    deleted = (
        await service.delete_and_erase(monitor_id)
        if erase
        else await service.delete_radar_service(monitor_id)
    )
    if not deleted:
        raise HTTPException(
            404, f"RADAR service '{monitor_id}' not found or could not be deleted"
        )
    return Response(status_code=204)


@router.get("/{monitor_id}/data", response_model=EndedMonitorData)
@shared_limit_fetch
async def ended_monitor_data(
    request: Request,
    monitor_id: str,
    ended: EndedMonitors = Depends(get_ended_monitors),
):
    """What erasing an ended monitor would remove. 409 while it still runs."""
    return await ended.data(monitor_id)


@router.delete("/{monitor_id}/data", response_model=EndedMonitorData)
@shared_limit_execute
async def erase_ended_monitor(
    request: Request,
    monitor_id: str,
    ended: EndedMonitors = Depends(get_ended_monitors),
):
    """Erase an ended monitor's results, alarms, runs and history. Needs
    `manage_monitors`; 409 while it still runs. Answers with what was erased."""
    return await ended.erase(monitor_id)
