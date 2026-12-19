"""Monitoring designs, their components, activations, blocks and proposals.

Each route has its own budget per caller: polling reads, compiler runs and
changes are limited separately.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from off_key_core.auth.agents import OPEN_TO_AGENTS, STARTS_SERVICES, shadow_refusal
from off_key_core.config.logs import log_security_event
from off_key_core.db.models import Agent, User
from off_key_core.models.pipeline_edits import edit_design
from off_key_core.models.pipeline_reports import bounded_validation_report
from off_key_core.models.pipeline_search import search_components
from off_key_core.models.pipelines import (
    pipeline_catalog,
    pipeline_component,
)
from off_key_core.models.pipelines import validate_pipeline as check_design
from off_key_core.schemas.forecast import ForecastModelInfo
from off_key_core.schemas.pipeline_tools import (
    ComponentSearchPage,
    ComponentSearchQuery,
    DesignEditRequest,
    DesignEditResult,
)
from off_key_core.schemas.pipelines import (
    ForecastModelCatalog,
    ForecastModelDownload,
    PipelineActivationRequest,
    PipelineActivationView,
    PipelineApplyRequest,
    PipelineBlockCreate,
    PipelineBlockList,
    PipelineBlockView,
    PipelineCatalog,
    PipelineComponent,
    PipelineCreate,
    PipelineDraftSave,
    PipelineHistoryPage,
    PipelineHistoryQuery,
    PipelineLayout,
    PipelineListPage,
    PipelineListQuery,
    PipelineMetadataChange,
    PipelineProposalCreate,
    PipelineProposalDecision,
    PipelineProposalList,
    PipelineProposalView,
    PipelinePublish,
    PipelineRevisionPage,
    PipelineRevisionQuery,
    PipelineRevisionView,
    PipelineRunTimeline,
    PipelineRuntimeState,
    PipelineServiceView,
    PipelineValidateRequest,
    PipelineValidationReport,
    PipelineView,
    PipelineWorkspace,
    ProposalStatus,
)
from off_key_domain.config.config import get_tactic_settings
from off_key_domain.services.pipelines import forecast_models
from off_key_domain.services.pipelines.activation import (
    PipelineActivations,
)
from off_key_domain.services.pipelines.blocks import PipelineBlocks
from off_key_domain.services.pipelines.library import PipelineLibrary
from off_key_domain.services.pipelines.proposals import (
    PipelineProposals,
)

from ...providers import (
    get_pipeline_activations,
    get_pipeline_blocks,
    get_pipeline_library,
    get_pipeline_proposals,
)
from ...settings import get_app_settings
from ..access import caller_key, current_caller, current_member
from ..errors import DomainErrorRoute
from ..rate_limiter import client_ip, limiter


async def member_scope(
    request: Request,
    caller: User | Agent = Depends(current_caller),
):
    request.state.pipeline_member_id = caller_key(caller, request)


def member_key(request: Request) -> str:
    if getattr(request.state, "demo_guest", False):
        return f"demo:{client_ip(request)}"
    return request.state.pipeline_member_id


def member_router() -> APIRouter:
    return APIRouter(dependencies=[Depends(member_scope)], route_class=DomainErrorRoute)


router = member_router()
components_router = member_router()
forecast_models_router = member_router()
blocks_router = member_router()
activations_router = member_router()
proposals_router = member_router()
monitor_pipeline_router = member_router()
read_limit = limiter.shared_limit(
    lambda: f"{get_app_settings().PIPELINE_READS_PER_MINUTE}/minute",
    scope="pipeline-reads",
    key_func=member_key,
)
write_limit = limiter.shared_limit(
    "30/minute", scope="pipeline-writes", key_func=member_key
)
compile_limit = limiter.shared_limit(
    "120/minute", scope="pipeline-validation", key_func=member_key
)


async def invoke(operation):
    """Await a design operation; a design it cannot work with answers 422."""
    try:
        return await operation
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post(
    "/apply",
    response_model=PipelineActivationView,
    status_code=202,
    openapi_extra=STARTS_SERVICES,
)
@write_limit
async def apply_pipeline(
    request: Request,
    change: PipelineApplyRequest,
    caller: User | Agent = Depends(current_caller),
    activations: PipelineActivations = Depends(get_pipeline_activations),
):
    """Start or replace a monitor from a design in one step. Needs `manage_monitors`.

    Saves the design, publishes a revision and activates it on the readings in
    `bindings` (input slot id to catalogue reading id). `replace_monitor_id`
    swaps out a running monitor. With `shadow` the monitor records each alarm
    it would raise as muted evidence and raises none; replacing it without
    `shadow` takes it live. Repeating a request with the same
    `idempotency_key` returns the first activation instead of starting another.
    `rationale` and `test_run_id` are kept with the monitor as why it runs.
    Answers 202: poll the activation until its `phase` settles. A key for an
    agent may start, not replace, must give a `rationale`, and one that starts
    in shadow only gets 403 without `shadow`.
    """
    if isinstance(caller, Agent):
        # A key adds a service. Taking a running one away stays with a member.
        if change.replace_service_id is not None:
            raise HTTPException(
                403, "Replacing a running service needs a member, not a key"
            )
        refusal = shadow_refusal(starts=caller.starts, shadow=change.shadow)
        if refusal:
            raise HTTPException(403, refusal)
        if change.rationale is None:
            # Members read it next to the monitor to know why a key started it.
            raise HTTPException(
                422,
                "A key starts a monitor with a rationale: what it watches, why "
                "this design, the evidence and its limits.",
            )
        log_security_event(
            "agent_service_start",
            caller.name,
            {
                "agent_id": caller.id,
                "service": change.display_name,
                "shadow": change.shadow,
            },
        )
    return await invoke(activations.apply(change, caller))


@monitor_pipeline_router.get(
    "/overview", response_model=PipelineWorkspace, openapi_extra=OPEN_TO_AGENTS
)
@read_limit
async def get_monitor_overview(
    request: Request,
    selected_monitor_id: str | None = Query(default=None, max_length=100),
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """What the Monitoring page loads: every monitor, whether designs may be
    edited, and the live pipeline state of `selected_monitor_id`.
    """
    return await library.workspace(selected_monitor_id)


@components_router.get("", response_model=PipelineCatalog, openapi_extra=OPEN_TO_AGENTS)
@read_limit
async def list_pipeline_components(request: Request):
    """The components a design may use and the starting templates.

    Each component has its `group`, one `description`, `details` where there
    is more to know, and its settings as `fields` with help, bounds and
    defaults. Keys that would be empty are left out. The JSON schema of a
    component's settings is not part of the listing; read the component for it.
    """
    return pipeline_catalog(get_tactic_settings().config.pipeline_authoring_enabled)


@components_router.get(
    "/search", response_model=ComponentSearchPage, openapi_extra=OPEN_TO_AGENTS
)
@read_limit
async def search_pipeline_components(
    request: Request, query: Annotated[ComponentSearchQuery, Query()]
):
    """Find components by what they are for, a few lines each.

    `query` says what the step should do, such as `calm noise` or `seasonal
    forecast`; `kind`, `group` and `learning` narrow the answer. The best fit
    comes first. A component fits when its name, its description or one of its
    settings answers a word of the query, and rare words count for more than
    common ones. Without a query every component the filters leave is listed.
    Each answer has the component's `id`, `label`, `group`, one `description`
    and the names of its `settings`; read the component for the rest.
    """
    return search_components(query)


@components_router.get(
    "/{component_id}", response_model=PipelineComponent, openapi_extra=OPEN_TO_AGENTS
)
@read_limit
async def get_pipeline_component(request: Request, component_id: str):
    """One component as the listing has it, with the JSON schema of its
    settings as `parameter_schema`.
    """
    component = pipeline_component(component_id)
    if component is None:
        raise HTTPException(404, "Pipeline component not found")
    return component


@forecast_models_router.get(
    "", response_model=ForecastModelCatalog, openapi_extra=OPEN_TO_AGENTS
)
@read_limit
async def list_forecast_models(request: Request):
    """The models of the deployment's forecast service, which pretrained
    forecaster steps use, each with its `status` (`not_downloaded`,
    `downloading` with `progress` from 0 to 1, `ready`, or `failed` with the
    `error`). `service` is `not_deployed` where the deployment has no forecast
    service, and `unreachable` while it does not answer; `models` is then empty.
    """
    return await run_in_threadpool(forecast_models.forecast_models)


@forecast_models_router.post(
    "/downloads", response_model=ForecastModelInfo, status_code=202
)
@write_limit
async def download_forecast_model(request: Request, change: ForecastModelDownload):
    """Have the forecast service download a model's weights. Needs `manage_monitors`.

    Answers 202 at once with the model's state: poll the list for its progress.
    A model that is ready or already downloading is left as it is, and a failed
    download starts again. Answers 409 where the deployment has no forecast
    service, 404 for a model it does not offer, and 503 while it does not answer.
    """
    try:
        return await run_in_threadpool(forecast_models.request_download, change.model)
    except forecast_models.ForecastServiceUnreachable as exc:
        raise HTTPException(
            503, "The forecast service does not answer. Try again shortly."
        ) from exc


def _without_members(proposal):
    """What a public demo guest sees of a proposal: an agent by its name, a
    member only as a member. A member's email never leaves the installation."""
    hidden: dict = {"decided_by": "A member" if proposal.decided_by else None}
    if proposal.author_kind == "member":
        hidden["author"] = "A member"
    return proposal.model_copy(update=hidden)


@proposals_router.get(
    "", response_model=PipelineProposalList, openapi_extra=OPEN_TO_AGENTS
)
@read_limit
async def list_pipeline_proposals(
    request: Request,
    status: Annotated[
        ProposalStatus | None,
        Query(description="Only proposals in this state, such as `open`."),
    ] = None,
    proposals: PipelineProposals = Depends(get_pipeline_proposals),
):
    """Proposals, the newest first, without their designs.

    A proposal is a design handed to a member to decide on. `decision_note`
    carries what the member answered.
    """
    result = await proposals.list(status)
    if getattr(request.state, "demo_guest", False):
        result = result.model_copy(
            update={"items": [_without_members(item) for item in result.items]}
        )
    return result


@proposals_router.post(
    "",
    response_model=PipelineProposalView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
@write_limit
async def create_pipeline_proposal(
    request: Request,
    change: PipelineProposalCreate,
    caller: User | Agent = Depends(current_caller),
    proposals: PipelineProposals = Depends(get_pipeline_proposals),
):
    """Hand a design to a member to decide on. Needs `manage_monitors`, or a key.

    Give the `name` the monitor would carry and the `reason` for it, with the
    `bindings` it would run on and, where there is one, the Dojo run that tested
    it as `test_run_id`. That run must have succeeded, on this very design:
    a run of another design answers 422, and titles do not count as a
    difference. `replace_monitor_id` names a running monitor the design is
    meant to take the place of. The design must check without errors.
    Answers 409 while 50 proposals wait for a decision.
    """
    return await proposals.create(change, caller)


@proposals_router.get(
    "/{proposal_id}",
    response_model=PipelineProposalView,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def get_pipeline_proposal(
    request: Request,
    proposal_id: str,
    proposals: PipelineProposals = Depends(get_pipeline_proposals),
):
    """One proposal with its design, layout and bindings."""
    result = await proposals.get(proposal_id)
    if getattr(request.state, "demo_guest", False):
        result = _without_members(result)
    return result


@proposals_router.post("/{proposal_id}/decision", response_model=PipelineProposalView)
@write_limit
async def decide_pipeline_proposal(
    request: Request,
    proposal_id: str,
    decision: PipelineProposalDecision,
    member: User = Depends(current_member),
    proposals: PipelineProposals = Depends(get_pipeline_proposals),
):
    """Accept or decline a proposal. Needs `manage_monitors`; a key cannot decide.

    Accepting records the decision and starts nothing: start the design with
    `POST /v1/pipelines/apply`. Answers 409 once the proposal is decided or
    withdrawn.
    """
    return await proposals.decide(proposal_id, decision, member)


@proposals_router.post(
    "/{proposal_id}/withdraw",
    response_model=PipelineProposalView,
    openapi_extra=OPEN_TO_AGENTS,
)
@write_limit
async def withdraw_pipeline_proposal(
    request: Request,
    proposal_id: str,
    caller: User | Agent = Depends(current_caller),
    proposals: PipelineProposals = Depends(get_pipeline_proposals),
):
    """Take back a proposal that still waits. Only its author can; others get 403."""
    return await proposals.withdraw(proposal_id, caller)


@proposals_router.delete(
    "/{proposal_id}", status_code=204, openapi_extra=OPEN_TO_AGENTS
)
@write_limit
async def delete_pipeline_proposal(
    request: Request,
    proposal_id: str,
    caller: User | Agent = Depends(current_caller),
    proposals: PipelineProposals = Depends(get_pipeline_proposals),
):
    """Delete a proposal of yours once it was withdrawn or declined.

    Only its author can; others get 403. A proposal that waits answers 409
    until it is withdrawn, and an accepted one stays, as why a monitor runs.
    """
    await proposals.remove(proposal_id, caller)
    return Response(status_code=204)


@blocks_router.get("", response_model=PipelineBlockList, openapi_extra=OPEN_TO_AGENTS)
@read_limit
async def list_pipeline_blocks(
    request: Request, blocks: PipelineBlocks = Depends(get_pipeline_blocks)
):
    """Every saved block, by name. A block is a chain of steps with their
    settings that the composer copies into a design.
    """
    return await blocks.list()


@blocks_router.post(
    "",
    response_model=PipelineBlockView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
@write_limit
async def create_pipeline_block(
    request: Request,
    change: PipelineBlockCreate,
    caller: User | Agent = Depends(current_caller),
    blocks: PipelineBlocks = Depends(get_pipeline_blocks),
):
    """Save a chain of steps as a block. Needs `manage_monitors`, or a key.

    `steps` are in order, each feeding the next; a block holds steps that
    take features and give features, and may end in a detector, so that it
    scores. A key passes `run_id`, a finished Dojo run whose design ran
    these steps; the block keeps what the run found. Answers 409 for a name
    that is taken or once the library holds 100 blocks.
    """
    return await invoke(blocks.create(change, caller))


@blocks_router.delete("/{block_id}", status_code=204, openapi_extra=OPEN_TO_AGENTS)
@write_limit
async def delete_pipeline_block(
    request: Request,
    block_id: str,
    caller: User | Agent = Depends(current_caller),
    blocks: PipelineBlocks = Depends(get_pipeline_blocks),
):
    """Delete a block. Needs `manage_monitors`; a key deletes the blocks it saved.

    Designs that copied its steps keep them.
    """
    await blocks.remove(block_id, caller)
    return Response(status_code=204)


@router.get("", response_model=PipelineListPage, openapi_extra=OPEN_TO_AGENTS)
@read_limit
async def list_pipelines(
    request: Request,
    query: Annotated[PipelineListQuery, Query()],
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Saved designs, paged."""
    return await invoke(library.list(query))


@router.post("", response_model=PipelineView, status_code=201)
@write_limit
async def create_pipeline(
    request: Request,
    change: PipelineCreate,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Save a new design as a draft. Needs `manage_monitors`."""
    return await invoke(library.create(change))


@router.post(
    "/validate", response_model=PipelineValidationReport, openapi_extra=OPEN_TO_AGENTS
)
@compile_limit
async def validate_unsaved_design(request: Request, change: PipelineValidateRequest):
    """Check a design without saving it: issues, and with `selected_node_id` the
    fields available at that node.
    """
    return bounded_validation_report(
        check_design(change.definition), change.selected_node_id
    )


@router.post("/edit", response_model=DesignEditResult, openapi_extra=OPEN_TO_AGENTS)
@compile_limit
async def edit_unsaved_design(request: Request, change: DesignEditRequest):
    """Change a design in small edits, without saving it. Needs `manage_monitors`.

    Send the `definition` and `layout` you hold with the `edits` to make, in
    order: `add_step`, `remove_step`, `replace_step`, `set_params`,
    `set_label`, `connect`, `disconnect`, `add_input`, `remove_input`,
    `set_settings`, `add_note` and `remove_note`. Left out, the design starts
    empty. The answer is the changed design, the ids the edits `added`, and
    the `report` a check gives: issues, and the features at every step.

    Either every edit is made or none. An edit that cannot be made, such as
    one that names a step the design does not have, answers 422 and says
    which edit it was. A design that results but would not run is no error;
    its issues are in the report. New steps get a place on the canvas beside
    the step they follow, so the design reads well when a person opens it.
    """
    try:
        return edit_design(change)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/{pipeline_id}", response_model=PipelineView, openapi_extra=OPEN_TO_AGENTS)
@read_limit
async def get_pipeline(
    request: Request,
    pipeline_id: str,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """One design with its draft graph, its `version` and its revisions."""
    return await invoke(library.get(pipeline_id))


@router.patch("/{pipeline_id}", response_model=PipelineView)
@write_limit
async def update_pipeline(
    request: Request,
    pipeline_id: str,
    change: PipelineMetadataChange,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Rename, describe or archive a design. Needs `manage_monitors`.

    Send the current `expected_version`; a stale one answers 409.
    """
    return await invoke(library.metadata(pipeline_id, change))


@router.put("/{pipeline_id}/draft", response_model=PipelineView)
@write_limit
async def save_draft(
    request: Request,
    pipeline_id: str,
    change: PipelineDraftSave,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Replace a design's draft graph and layout. Needs `manage_monitors`.

    Send the current `expected_version`; a stale one answers 409.
    """
    return await invoke(library.save_draft(pipeline_id, change))


@router.post("/{pipeline_id}/validate", response_model=PipelineValidationReport)
@compile_limit
async def validate_pipeline(
    request: Request,
    pipeline_id: str,
    change: PipelineValidateRequest,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Check a graph against a saved design without saving it."""
    return await invoke(
        library.validate(pipeline_id, change.definition, change.selected_node_id)
    )


@router.get(
    "/{pipeline_id}/revisions",
    response_model=PipelineRevisionPage,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def list_pipeline_revisions(
    request: Request,
    pipeline_id: str,
    query: Annotated[PipelineRevisionQuery, Query()],
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Published revisions of a design, newest first, paged by `next_before`."""
    return await invoke(library.revisions(pipeline_id, query))


@router.post(
    "/{pipeline_id}/revisions",
    response_model=PipelineRevisionView,
    status_code=201,
)
@write_limit
async def publish_revision(
    request: Request,
    pipeline_id: str,
    change: PipelinePublish,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Freeze the current draft as a new revision that monitors can run.

    Needs `manage_monitors`. Send the current `expected_version`.
    """
    return await invoke(library.publish(pipeline_id, change))


@router.get(
    "/{pipeline_id}/revisions/{revision_id}",
    response_model=PipelineRevisionView,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def get_revision(
    request: Request,
    pipeline_id: str,
    revision_id: str,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """One published revision with its graph and fingerprint."""
    return await invoke(library.revision(pipeline_id, revision_id))


@router.get(
    "/{pipeline_id}/revisions/{revision_id}/metadata",
    response_model=PipelineValidationReport,
    openapi_extra=OPEN_TO_AGENTS,
)
@compile_limit
async def get_revision_metadata(
    request: Request,
    pipeline_id: str,
    revision_id: str,
    selected_node_id: str = Query(min_length=1, max_length=100),
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Validation of a published revision, with the fields available at
    `selected_node_id`.
    """
    return await invoke(
        library.revision_metadata(pipeline_id, revision_id, selected_node_id)
    )


@activations_router.post("", response_model=PipelineActivationView, status_code=202)
@write_limit
async def activate_pipeline(
    request: Request,
    change: PipelineActivationRequest,
    activations: PipelineActivations = Depends(get_pipeline_activations),
):
    """Run a published revision as a monitor. Needs `manage_monitors`.

    `bindings` maps each input slot to a catalogue reading id. Answers 202 with
    an activation: poll it until its `phase` is `succeeded`, `failed` or
    `cancelled`. Repeating a request with the same `idempotency_key` returns the
    first activation instead of starting another.
    """
    return await invoke(activations.submit(change))


@activations_router.get(
    "/{activation_id}",
    response_model=PipelineActivationView,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def get_activation(
    request: Request,
    activation_id: str,
    activations: PipelineActivations = Depends(get_pipeline_activations),
):
    """Progress of an activation: its `phase`, the monitor it starts and any issues."""
    return await invoke(activations.get(activation_id))


@activations_router.post(
    "/{activation_id}/cancel",
    response_model=PipelineActivationView,
    openapi_extra=STARTS_SERVICES,
)
@write_limit
async def cancel_activation(
    request: Request,
    activation_id: str,
    activations: PipelineActivations = Depends(get_pipeline_activations),
):
    """Cancel an activation that has not finished. Needs `manage_monitors`."""
    return await invoke(activations.cancel(activation_id))


@monitor_pipeline_router.get(
    "/{monitor_id}/pipeline",
    response_model=PipelineServiceView,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def get_monitor_pipeline(
    request: Request,
    monitor_id: str,
    selected_node_id: str | None = Query(default=None, min_length=1, max_length=100),
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """The design a monitor runs, its current run, recent run history and
    validation, optionally for `selected_node_id`.
    """
    return await invoke(library.service(monitor_id, selected_node_id))


@monitor_pipeline_router.get(
    "/{monitor_id}/pipeline/history",
    response_model=PipelineHistoryPage,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def list_monitor_pipeline_history(
    request: Request,
    monitor_id: str,
    query: Annotated[PipelineHistoryQuery, Query()],
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Earlier runs this monitor replaced, most recent first. For the next page
    ask for the history of `next_monitor_id`.
    """
    return await invoke(library.history(monitor_id, query))


@monitor_pipeline_router.get(
    "/{monitor_id}/pipeline/timeline",
    response_model=PipelineRunTimeline,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def get_monitor_pipeline_timeline(
    request: Request,
    monitor_id: str,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """What a monitor's run went through, oldest event first, and how it ended."""
    return await invoke(library.timeline(monitor_id))


@monitor_pipeline_router.get(
    "/{monitor_id}/pipeline/metadata",
    response_model=PipelineValidationReport,
    openapi_extra=OPEN_TO_AGENTS,
)
@compile_limit
async def get_monitor_pipeline_metadata(
    request: Request,
    monitor_id: str,
    selected_node_id: str = Query(min_length=1, max_length=100),
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Validation of a monitor's design, with the fields available at
    `selected_node_id`.
    """
    return await invoke(library.service_metadata(monitor_id, selected_node_id))


@monitor_pipeline_router.get(
    "/{monitor_id}/pipeline/state",
    response_model=PipelineRuntimeState | None,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def get_monitor_pipeline_state(
    request: Request,
    monitor_id: str,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """The diagnostic snapshot a running monitor last reported for its nodes."""
    return await invoke(library.pipeline_state(monitor_id))


@monitor_pipeline_router.put(
    "/{monitor_id}/pipeline/layout", response_model=PipelineLayout
)
@write_limit
async def save_monitor_pipeline_layout(
    request: Request,
    monitor_id: str,
    layout: PipelineLayout,
    library: PipelineLibrary = Depends(get_pipeline_library),
):
    """Store where a monitor's nodes sit on the canvas; the graph is unchanged.

    Needs `manage_monitors`.
    """
    return await invoke(library.layout(monitor_id, layout))
