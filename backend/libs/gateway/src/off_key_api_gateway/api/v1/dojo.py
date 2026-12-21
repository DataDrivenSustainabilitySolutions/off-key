"""Dojo datasets and runs: replay detection designs over stored time series.

Open to members whose role grants `use_dojo`, reads included.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from off_key_core.auth.agents import OPEN_TO_AGENTS
from off_key_core.auth.permissions import Permission
from off_key_core.db.models import Agent, User
from off_key_core.schemas.dojo import (
    MAX_UPLOAD_BYTES,
    CsvImportQuery,
    DatasetChange,
    DatasetCsvExportQuery,
    DatasetFromHistory,
    DatasetListPage,
    DatasetListQuery,
    DatasetPointsPage,
    DatasetPointsQuery,
    DatasetProfile,
    DatasetView,
    DatasetWithFaults,
    DojoDeletion,
    DojoDeletionResult,
    LabelBatch,
    LabelChange,
    LabelCreate,
    LabelList,
    LabelRule,
    LabelSuggestionList,
    LabelSuggestionQuery,
    LabelView,
    PendingLabelAccept,
    PendingLabelDismiss,
    PendingLabelList,
    PendingLabelProposal,
    PendingLabelsMade,
    SeriesProfile,
)
from off_key_domain.services.dojo.datasets import DojoDatasets
from off_key_domain.services.dojo.deletions import DojoDeletions
from off_key_domain.services.dojo.labels import DojoLabels
from off_key_domain.services.dojo.pending_labels import DojoPendingLabels

from ...providers import (
    get_dojo_datasets,
    get_dojo_datasets_streaming,
    get_dojo_deletions,
    get_dojo_labels,
    get_dojo_pending_labels,
)
from ..access import (
    acting_for,
    agent_of,
    caller_key,
    member_id,
    require_permission,
)
from ..errors import DomainErrorRoute
from ..rate_limiter import client_ip, limiter

use_dojo = require_permission(Permission.use_dojo)
manage_monitors = require_permission(Permission.manage_monitors)


async def member_scope(request: Request, caller: User | Agent = Depends(use_dojo)):
    request.state.dojo_member_id = caller_key(caller, request)


def _refuse_shared_replace(request: Request, replace: bool) -> None:
    """The hosted assistant answers every member under one key, so what it
    made is not only this member's: it never dismisses its labels wholesale."""
    if replace and acting_for(request) is not None:
        raise HTTPException(
            403,
            "The assistant may not replace pending labels. Propose the new ones "
            "and let the member dismiss the old ones.",
        )


def member_key(request: Request) -> str:
    if getattr(request.state, "demo_guest", False):
        return f"demo:{client_ip(request)}"
    return request.state.dojo_member_id


router = APIRouter(dependencies=[Depends(member_scope)], route_class=DomainErrorRoute)
read_limit = limiter.shared_limit("240/minute", scope="dojo-reads", key_func=member_key)
write_limit = limiter.shared_limit(
    "30/minute", scope="dojo-writes", key_func=member_key
)
upload_limit = limiter.shared_limit(
    "6/minute", scope="dojo-uploads", key_func=member_key
)


@router.get("/datasets", response_model=DatasetListPage, openapi_extra=OPEN_TO_AGENTS)
@read_limit
async def list_dojo_datasets(
    request: Request,
    query: Annotated[DatasetListQuery, Query()],
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """Datasets in the Dojo, newest first, with their size and time span.

    `mine=true` keeps the datasets the caller made: a key's own, or the
    member's own.
    """
    return await datasets.list(query, caller)


@router.post(
    "/datasets/csv",
    response_model=DatasetView,
    status_code=201,
    openapi_extra={
        **OPEN_TO_AGENTS,
        "requestBody": {
            "required": True,
            "description": "The CSV file itself, UTF-8, at most 100 MB.",
            "content": {"text/csv": {"schema": {"type": "string"}}},
        },
    },
)
@upload_limit
async def import_dojo_csv(
    request: Request,
    query: Annotated[CsvImportQuery, Query()],
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """Create a dataset from a CSV sent as the request body.

    `layout=wide` (default) reads one timestamp column, the first unless
    `timestamp_column` names another, and one series per remaining column.
    `layout=long` reads one value per row from the `series`, `timestamp` and
    `value` columns. Timestamps are ISO 8601 or Unix epoch seconds or
    milliseconds; without a zone they are UTC. The delimiter (`,` `;` tab `|`)
    is detected from the header, and with `;` or tab a decimal comma is
    accepted. Empty cells are skipped. Pass `hide_labels=true` (members only)
    to keep the dataset's labels hidden from agent keys. Limits: 64 series,
    5,000,000 values.
    """
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Upload at most 100 MB of CSV")
    body = await request.body()
    if len(body) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Upload at most 100 MB of CSV")
    return await datasets.import_csv(
        body,
        query,
        created_by=member_id(caller),
        created_by_agent=agent_of(caller),
    )


@router.post(
    "/datasets/history",
    response_model=DatasetView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
@write_limit
async def import_dojo_history(
    request: Request,
    change: DatasetFromHistory,
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """Create a dataset by copying recorded readings for one time window.

    `reading_ids` are reading ids from `GET /v1/catalogue`. Each becomes
    one series named after the reading. Without `start`, everything still
    stored up to `end` is copied. The copy is frozen: later retention or
    catalogue edits do not change it.
    """
    return await datasets.import_history(
        change, created_by=member_id(caller), created_by_agent=agent_of(caller)
    )


@router.post(
    "/datasets/{dataset_id}/faults",
    response_model=DatasetView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
@write_limit
async def inject_dojo_faults(
    request: Request,
    dataset_id: str,
    change: DatasetWithFaults,
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """Copy a dataset with faults written in, to test what a design catches.

    Each fault is a step, a drift, a frozen value or a gap on one series
    between two times, and becomes a label of the copy, so a run's metrics
    say how many the design detected and how late. The copy keeps the
    dataset's own labels; faults may not overlap them or each other.
    """
    return await datasets.inject_faults(
        dataset_id,
        change,
        created_by=member_id(caller),
        created_by_agent=agent_of(caller),
    )


@router.get(
    "/datasets/{dataset_id}", response_model=DatasetView, openapi_extra=OPEN_TO_AGENTS
)
@read_limit
async def get_dojo_dataset(
    request: Request,
    dataset_id: str,
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """One dataset with its series, their units and time spans. A dataset with
    hidden labels keeps where its faults lie from keys."""
    return await datasets.get(dataset_id, caller)


@router.get(
    "/datasets/{dataset_id}/csv",
    response_class=StreamingResponse,
    openapi_extra=OPEN_TO_AGENTS,
    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
)
@read_limit
async def export_dojo_dataset_csv(
    request: Request,
    dataset_id: str,
    query: Annotated[DatasetCsvExportQuery, Query()],
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets_streaming),
):
    """Stream a dataset as wide CSV (`timestamp` and one column per series).

    The output can be replayed locally with `off_key_radar.dojo.local` or
    re-imported with `POST /v1/dojo/datasets/csv`. Pass `include_labels=true`
    to append a `0`/`1` label column; agent keys are refused when the
    dataset's labels are hidden.
    """
    filename, stream = await datasets.export_csv(
        dataset_id, include_labels=query.include_labels, caller=caller
    )
    return StreamingResponse(
        stream,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.patch("/datasets/{dataset_id}", response_model=DatasetView)
@write_limit
async def change_dojo_dataset(
    request: Request,
    dataset_id: str,
    change: DatasetChange,
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """Rename a dataset, change its description, or toggle whether its labels
    are hidden from agent keys."""
    return await datasets.change(dataset_id, change)


@router.delete("/datasets/{dataset_id}", status_code=204, openapi_extra=OPEN_TO_AGENTS)
@write_limit
async def delete_dojo_dataset(
    request: Request,
    dataset_id: str,
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """Delete a dataset and all its values and runs. This cannot be undone.

    A key deletes only a dataset it made, holding only runs it queued, and none
    of them the test of a proposal that waits or was accepted or of a monitor;
    others answer 403 or 409.
    """
    await datasets.remove(dataset_id, caller)
    return Response(status_code=204)


@router.post(
    "/deletions", response_model=DojoDeletionResult, openapi_extra=OPEN_TO_AGENTS
)
@write_limit
async def delete_dojo_items(
    request: Request,
    body: DojoDeletion,
    caller: User | Agent = Depends(use_dojo),
    deletions: DojoDeletions = Depends(get_dojo_deletions),
):
    """Delete several experiments and datasets at once. This cannot be undone.

    Experiments go first, then datasets. Each item follows the rules of its
    own delete, and one that is refused is named with its reason while the
    others are deleted.
    """
    return await deletions.remove(body, caller)


@router.get(
    "/datasets/{dataset_id}/series/{series_id}/points",
    response_model=DatasetPointsPage,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def list_dojo_points(
    request: Request,
    dataset_id: str,
    series_id: str,
    query: Annotated[DatasetPointsQuery, Query()],
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """The values of one series in time order, a page at a time.

    Pass the returned `next_after` as `after` to continue; it is null on the
    last page.
    """
    return await datasets.points(dataset_id, series_id, query)


@router.get(
    "/datasets/{dataset_id}/profile",
    response_model=DatasetProfile,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def profile_dojo_dataset(
    request: Request,
    dataset_id: str,
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """A whole dataset at a glance: each series' course, values, level change
    and cycles, which series move together, and where the labels lie."""
    return await datasets.profile_dataset(dataset_id, caller)


@router.get(
    "/datasets/{dataset_id}/series/{series_id}/profile",
    response_model=SeriesProfile,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def profile_dojo_series(
    request: Request,
    dataset_id: str,
    series_id: str,
    caller: User | Agent = Depends(use_dojo),
    datasets: DojoDatasets = Depends(get_dojo_datasets),
):
    """One series in full: its values, course and level change, and how it
    relates to its own past: autocorrelation, suggested lags and cycles."""
    return await datasets.profile(dataset_id, series_id, caller)


@router.get(
    "/datasets/{dataset_id}/labels",
    response_model=LabelList,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def list_dojo_labels(
    request: Request,
    dataset_id: str,
    caller: User | Agent = Depends(use_dojo),
    labels: DojoLabels = Depends(get_dojo_labels),
):
    """The dataset's labels, each a time interval with a known problem,
    ordered by start. A dataset with hidden labels keeps them from keys."""
    return await labels.list(dataset_id, caller)


@router.get(
    "/datasets/{dataset_id}/label-suggestions",
    response_model=LabelSuggestionList,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def suggest_dojo_labels(
    request: Request,
    dataset_id: str,
    query: Annotated[LabelSuggestionQuery, Query()],
    caller: User | Agent = Depends(use_dojo),
    labels: DojoLabels = Depends(get_dojo_labels),
):
    """Alarms live monitors recorded on the readings the dataset was copied
    from, inside its time span, as candidate labels.

    Alarms closer together than `gap_seconds` form one suggestion. Nothing is
    stored: add a suggestion with `POST .../labels`. An uploaded dataset has
    no recorded readings and gets none.
    """
    return await labels.suggestions(dataset_id, query, caller)


@router.post("/datasets/{dataset_id}/labels", response_model=LabelView, status_code=201)
@write_limit
async def create_dojo_label(
    request: Request,
    dataset_id: str,
    label: LabelCreate,
    user: User = Depends(use_dojo),
    labels: DojoLabels = Depends(get_dojo_labels),
):
    """Mark a known problem from `start_at` to `end_at`.

    Labels of one dataset may touch but not overlap, and must overlap the
    dataset's time span. A dataset holds at most 500. Run metrics read the
    labels when asked, so adding one re-scores every finished run.
    """
    return await labels.create(dataset_id, label, created_by=user.id)


@router.post(
    "/datasets/{dataset_id}/labels/batch", response_model=LabelList, status_code=201
)
@write_limit
async def create_dojo_labels(
    request: Request,
    dataset_id: str,
    batch: LabelBatch,
    user: User = Depends(use_dojo),
    labels: DojoLabels = Depends(get_dojo_labels),
):
    """Add up to 200 labels at once, as one write.

    All of them are added, or none when one is refused: labels may not
    overlap each other or the dataset's labels, and a dataset holds at most
    500. Returns the new labels in the order given.
    """
    created = await labels.create_many(dataset_id, batch.labels, created_by=user.id)
    return LabelList(items=created)


@router.get(
    "/datasets/{dataset_id}/pending-labels",
    response_model=PendingLabelList,
    openapi_extra=OPEN_TO_AGENTS,
)
@read_limit
async def list_dojo_pending_labels(
    request: Request,
    dataset_id: str,
    caller: User | Agent = Depends(use_dojo),
    pending: DojoPendingLabels = Depends(get_dojo_pending_labels),
):
    """Labels members and agents proposed, waiting for a member to add or
    dismiss them. They score no run until added."""
    return await pending.list(dataset_id, caller)


@router.post(
    "/datasets/{dataset_id}/pending-labels",
    response_model=PendingLabelsMade,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
@write_limit
async def propose_dojo_labels(
    request: Request,
    dataset_id: str,
    proposal: PendingLabelProposal,
    caller: User | Agent = Depends(use_dojo),
    pending: DojoPendingLabels = Depends(get_dojo_pending_labels),
):
    """Propose up to 200 intervals as labels, for a member to review.

    Say in `rule` how they were chosen. Intervals that overlap a label are
    left out and counted in `skipped`. With `replace`, your own pending labels
    on the dataset are dismissed first; with no intervals, that withdraws them.
    """
    _refuse_shared_replace(request, proposal.replace)
    return await pending.propose(dataset_id, proposal, caller)


@router.post(
    "/datasets/{dataset_id}/pending-labels/by-rule",
    response_model=PendingLabelsMade,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
@write_limit
async def propose_dojo_labels_by_rule(
    request: Request,
    dataset_id: str,
    rule: LabelRule,
    caller: User | Agent = Depends(use_dojo),
    pending: DojoPendingLabels = Depends(get_dojo_pending_labels),
):
    """Propose a label for every interval where a condition over the
    dataset's series holds, for a member to review.

    The condition is written as a Gate step writes one, with the series by
    name. Up to 200 intervals are proposed, the earliest first; those that
    overlap a label are left out.
    """
    _refuse_shared_replace(request, rule.replace)
    return await pending.propose_by_rule(dataset_id, rule, caller)


@router.post(
    "/datasets/{dataset_id}/pending-labels/accept",
    response_model=LabelList,
    status_code=201,
)
@write_limit
async def accept_dojo_pending_labels(
    request: Request,
    dataset_id: str,
    choice: PendingLabelAccept,
    user: User = Depends(use_dojo),
    pending: DojoPendingLabels = Depends(get_dojo_pending_labels),
):
    """Add pending labels as labels, each changed first if given.

    All of them are added, or none when one is refused, as with a batch of
    labels. A label keeps the rule that found it and the agent that proposed it.
    """
    added = await pending.accept(dataset_id, choice, created_by=user.id)
    return LabelList(items=added)


@router.post("/datasets/{dataset_id}/pending-labels/dismiss", status_code=204)
@write_limit
async def dismiss_dojo_pending_labels(
    request: Request,
    dataset_id: str,
    dismissal: PendingLabelDismiss,
    pending: DojoPendingLabels = Depends(get_dojo_pending_labels),
):
    """Dismiss pending labels without adding them."""
    await pending.dismiss(dataset_id, dismissal)
    return Response(status_code=204)


@router.patch("/datasets/{dataset_id}/labels/{label_id}", response_model=LabelView)
@write_limit
async def change_dojo_label(
    request: Request,
    dataset_id: str,
    label_id: str,
    change: LabelChange,
    labels: DojoLabels = Depends(get_dojo_labels),
):
    """Move a label's start or end, or change its note."""
    return await labels.change(dataset_id, label_id, change)


@router.delete("/datasets/{dataset_id}/labels/{label_id}", status_code=204)
@write_limit
async def delete_dojo_label(
    request: Request,
    dataset_id: str,
    label_id: str,
    labels: DojoLabels = Depends(get_dojo_labels),
):
    """Delete a label."""
    await labels.remove(dataset_id, label_id)
    return Response(status_code=204)
