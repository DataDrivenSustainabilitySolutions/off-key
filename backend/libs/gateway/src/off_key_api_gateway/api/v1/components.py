"""The component library: drafts agents and members write, built and replayed
in a sealed sandbox, and promoted under the promotion policy.

Agent keys reach every route here but deciding a review and setting the
policy, which stay with members.
"""

import asyncio
import os
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from off_key_core.auth.agents import OPEN_TO_AGENTS
from off_key_core.auth.permissions import Permission
from off_key_core.components import HOST_BUILTINS
from off_key_core.db.models import Agent, User
from off_key_core.schemas.components import (
    BuildView,
    ComponentDraft,
    ComponentTemplate,
    GraphReplayCreate,
    GraphReplayView,
    HostBuiltinComponentView,
    HostModelDownloadRequest,
    HostModelStatus,
    HostModelsView,
    LibraryComponentSummary,
    LibraryComponentView,
    PolicyUpdate,
    PolicyView,
    PromotionView,
    ReplayCreate,
    ReplayView,
    ReviewDecision,
    ReviewRequest,
    SavedGraphCreate,
    SavedGraphSummary,
    SavedGraphUpdate,
    SavedGraphView,
)
from off_key_core.utils.forecast_client import (
    ForecastClientSettings,
    ForecastServiceError,
    inference_router,
)
from off_key_domain.services.components.graphs import SavedGraphLibrary
from off_key_domain.services.components.library import ComponentLibrary

from ...providers import get_component_library, get_saved_graph_library
from ..access import current_member, require_permission
from ..errors import DomainErrorRoute

caller_may_design = require_permission(Permission.manage_monitors)
router = APIRouter(
    route_class=DomainErrorRoute, dependencies=[Depends(caller_may_design)]
)
policy_router = APIRouter(route_class=DomainErrorRoute)


def _inference_urls() -> tuple[str, str]:
    settings = ForecastClientSettings()
    primary = (
        settings.FORECAST_API_URL or os.environ.get("TACTIC_FORECAST_API_URL", "")
    ).strip()
    gpu = settings.GPU_INFERENCE_API_URL.strip()
    return primary, gpu


def _to_host_model_status(info) -> HostModelStatus:
    return HostModelStatus(
        id=info.id,
        family=info.family,
        label=info.label,
        task=info.task,
        device=info.device,
        multivariate=info.multivariate,
        parameters=info.parameters,
        download_bytes=info.download_bytes,
        status=info.status,
        progress=info.progress,
        error=info.error,
    )


@router.get(
    "", response_model=list[LibraryComponentSummary], openapi_extra=OPEN_TO_AGENTS
)
async def list_components(
    name: str | None = Query(None, description="Only the versions of this name."),
    stage: Literal["draft", "tested", "reviewed", "live"] | None = Query(None),
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Library components, newest first. A key sees its own drafts only."""
    return await library.listed(caller, name, stage)


@router.get("/template", response_model=ComponentTemplate, openapi_extra=OPEN_TO_AGENTS)
async def component_template(
    library: ComponentLibrary = Depends(get_component_library),
):
    """A `src/lib.rs` to start a draft from, the WIT contract and how to write one."""
    return library.template()


@router.get(
    "/host-models",
    response_model=HostModelsView,
    openapi_extra=OPEN_TO_AGENTS,
)
async def list_host_models():
    """Host-backed built-ins (Timestral, window-scorer) and inference service status."""
    components = [
        HostBuiltinComponentView(
            component=spec.component,
            name=spec.name,
            version=spec.version,
            digest=spec.digest,
            runtime=spec.runtime,
            card=spec.card,
        )
        for spec in HOST_BUILTINS.values()
    ]
    primary_url, gpu_url = _inference_urls()
    if not primary_url and not gpu_url:
        return HostModelsView(
            configured=False,
            available=False,
            error="FORECAST_API_URL is not configured on this server.",
            components=components,
            models=[],
        )
    try:
        client = inference_router(url=primary_url, gpu_url=gpu_url)
        infos = await asyncio.to_thread(client.models)
    except ForecastServiceError as exc:
        return HostModelsView(
            configured=True,
            available=False,
            error=str(exc),
            components=components,
            models=[],
        )
    return HostModelsView(
        configured=True,
        available=True,
        components=components,
        models=[_to_host_model_status(info) for info in infos],
    )


@router.post(
    "/host-models/download",
    response_model=HostModelStatus,
    status_code=202,
    openapi_extra=OPEN_TO_AGENTS,
)
async def download_host_model(body: HostModelDownloadRequest):
    """Ask the inference service to start downloading weights for one checkpoint."""
    primary_url, gpu_url = _inference_urls()
    if not primary_url and not gpu_url:
        raise HTTPException(503, "FORECAST_API_URL is not configured on this server.")
    try:
        client = inference_router(url=primary_url, gpu_url=gpu_url)
        info = await asyncio.to_thread(client.request_download, body.model)
    except ForecastServiceError as exc:
        raise HTTPException(exc.status or 503, str(exc)) from None
    return _to_host_model_status(info)


@router.post(
    "/replay-graph",
    response_model=GraphReplayView,
    openapi_extra=OPEN_TO_AGENTS,
)
async def replay_component_graph(
    request: GraphReplayCreate,
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Replay a pinned `aberration.graph/1` component graph over recorded
    telemetry or a Dojo dataset (including fault-injected copies and label scoring)."""
    return await library.replay_graph(caller, request)


@router.get(
    "/graphs", response_model=list[SavedGraphSummary], openapi_extra=OPEN_TO_AGENTS
)
async def list_saved_graphs(
    graphs: SavedGraphLibrary = Depends(get_saved_graph_library),
):
    """Saved component graphs in the workspace, newest updated first."""
    return await graphs.list_graphs()


@router.post(
    "/graphs",
    response_model=SavedGraphView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
async def create_saved_graph(
    body: SavedGraphCreate,
    graphs: SavedGraphLibrary = Depends(get_saved_graph_library),
):
    """Save a component graph (`aberration.graph/1`) and optional canvas layout."""
    return await graphs.create_graph(body)


@router.get(
    "/graphs/{graph_id}", response_model=SavedGraphView, openapi_extra=OPEN_TO_AGENTS
)
async def get_saved_graph(
    graph_id: str,
    graphs: SavedGraphLibrary = Depends(get_saved_graph_library),
):
    """Read one saved component graph and its canvas layout."""
    return await graphs.get_graph(graph_id)


@router.put(
    "/graphs/{graph_id}", response_model=SavedGraphView, openapi_extra=OPEN_TO_AGENTS
)
async def update_saved_graph(
    graph_id: str,
    body: SavedGraphUpdate,
    graphs: SavedGraphLibrary = Depends(get_saved_graph_library),
):
    """Update a saved component graph, its name/description, or its layout."""
    return await graphs.update_graph(graph_id, body)


@router.delete("/graphs/{graph_id}", status_code=204)
async def delete_saved_graph(
    graph_id: str,
    member: User = Depends(current_member),
    graphs: SavedGraphLibrary = Depends(get_saved_graph_library),
):
    """Delete a saved component graph (members only)."""
    _ = member
    await graphs.delete_graph(graph_id)
    return Response(status_code=204)


@router.post(
    "",
    response_model=LibraryComponentView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
async def write_component(
    draft: ComponentDraft,
    response: Response,
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Write a draft. Its id is the digest of its name and source, so the same
    draft written twice is the same version (200). A new version of a name
    names the latest one as `parent_id`; 409 if another came first."""
    view, new = await library.write(caller, draft)
    if not new:
        response.status_code = 200
    return view


@router.get(
    "/{component_id}", response_model=LibraryComponentView, openapi_extra=OPEN_TO_AGENTS
)
async def get_component(
    component_id: str,
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """One version: its card, source, diff to the version before, every
    version of its name, its replays and its promotions."""
    return await library.read(caller, component_id)


@router.post(
    "/{component_id}/build", response_model=BuildView, openapi_extra=OPEN_TO_AGENTS
)
async def build_component(
    component_id: str,
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Compile a version in the sandbox. A failed build is no error: read
    `build_log`. 503 when this server does not build components."""
    return await library.build(caller, component_id)


@router.post(
    "/{component_id}/replays",
    response_model=ReplayView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
async def replay_component(
    component_id: str,
    change: ReplayCreate,
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Replay recorded values of a reading through the version. A replay that
    runs every tick moves a draft to tested. A failed step is no error: read
    `failure`."""
    return await library.replay(caller, component_id, change)


@router.get(
    "/{component_id}/replays/{replay_id}",
    response_model=ReplayView,
    openapi_extra=OPEN_TO_AGENTS,
)
async def get_replay(
    component_id: str,
    replay_id: str,
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """One replay: where it fired, its outputs and its fuel per tick."""
    return await library.replay_view(caller, component_id, replay_id)


@router.post(
    "/{component_id}/reviews",
    response_model=PromotionView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
async def request_review(
    component_id: str,
    request: ReviewRequest,
    caller: User | Agent = Depends(caller_may_design),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Ask for a tested version to be reviewed for shadow or live monitors.
    The promotion policy decides who approves it, and the request is kept."""
    return await library.request_review(caller, component_id, request)


@router.post("/{component_id}/reviews/{promotion_id}", response_model=PromotionView)
async def decide_review(
    component_id: str,
    promotion_id: int,
    decision: ReviewDecision,
    member: User = Depends(current_member),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Approve or decline a review that waits for a member."""
    return await library.decide(member, component_id, promotion_id, decision)


@policy_router.get(
    "",
    response_model=PolicyView,
    dependencies=[Depends(caller_may_design)],
    openapi_extra=OPEN_TO_AGENTS,
)
async def get_policy(library: ComponentLibrary = Depends(get_component_library)):
    """Who approves a component's review, by target, role and agent key."""
    return await library.policy()


@policy_router.put(
    "",
    response_model=PolicyView,
    dependencies=[Depends(require_permission(Permission.manage_members))],
)
async def set_policy(
    update: PolicyUpdate,
    member: User = Depends(current_member),
    library: ComponentLibrary = Depends(get_component_library),
):
    """Replace the promotion policy's rules. The most specific rule that
    matches a request decides; with none, a member is asked."""
    return await library.set_policy(member, update)
