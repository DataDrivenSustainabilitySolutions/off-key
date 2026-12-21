"""Persisted reading-ID claim rules for monitors and pipeline activations."""

from collections.abc import Iterable

from sqlalchemy import select

from .models import MonitoringService, PipelineActivation

TERMINAL_ACTIVATION_PHASES = frozenset({"succeeded", "cancelled", "failed"})


def monitor_claim_condition():
    """A monitor keeps its claim until its stop completes."""
    return MonitoringService.active


async def pending_activations(session):
    return list(
        (
            await session.scalars(
                select(PipelineActivation).where(
                    PipelineActivation.phase.not_in(TERMINAL_ACTIVATION_PHASES)
                )
            )
        ).all()
    )


async def require_no_pipeline_activation(session) -> None:
    pending = (
        select(PipelineActivation.id)
        .where(PipelineActivation.phase.not_in(TERMINAL_ACTIVATION_PHASES))
        .exists()
    )
    if await session.scalar(select(pending)):
        raise ValueError(
            "Finish or cancel pending pipeline activations before beginning a release"
        )


def claimed_reading_ids(record) -> list[str]:
    """Return unique reading IDs claimed by a monitor or pending activation."""
    seen: list[str] = []
    explicit = getattr(record, "claim_reading_ids", None)
    if isinstance(explicit, list):
        for reading_id in explicit:
            if isinstance(reading_id, str) and reading_id and reading_id not in seen:
                seen.append(reading_id)
    launch = getattr(record, "launch_config", None)
    if isinstance(launch, dict):
        for section_name in ("pipeline", "component_graph"):
            section = launch.get(section_name)
            if not isinstance(section, dict):
                continue
            bindings = section.get("bindings")
            if not isinstance(bindings, list):
                continue
            for item in bindings:
                reading_id = (
                    item.get("reading_id")
                    if isinstance(item, dict)
                    else getattr(item, "reading_id", None)
                )
                if (
                    isinstance(reading_id, str)
                    and reading_id
                    and reading_id not in seen
                ):
                    seen.append(reading_id)
    return seen


def first_reading_overlap(
    requested: Iterable[str], claimed: Iterable[str]
) -> str | None:
    """Return the first reading ID present in both requested and claimed sets."""
    claimed_set = {str(reading_id) for reading_id in claimed if reading_id}
    for reading_id in requested:
        if str(reading_id) in claimed_set:
            return str(reading_id)
    return None


def claim_owners(active, pending, *, released: Iterable[str] = ()) -> set[str]:
    """Services that hold capacity: running owners not being replaced, plus
    every pending activation's target."""
    retiring = {item.predecessor_service_id for item in pending} | set(released)
    return {item.id for item in active if item.id not in retiring} | {
        item.service_id for item in pending
    }


async def monitors_holding_capacity(session) -> int:
    """How many monitors run or start now, as the capacity check counts them."""
    active = list(
        (
            await session.scalars(
                select(MonitoringService).where(monitor_claim_condition())
            )
        ).all()
    )
    return len(claim_owners(active, await pending_activations(session)))
