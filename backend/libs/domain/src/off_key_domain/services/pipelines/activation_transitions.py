"""What an activation does next, decided from facts alone.

The controller in ``activation.py`` holds the lease, takes locks, commits and
calls workloads. Each phase handler gathers the facts it needs, asks one
function here for the transition, and applies it. Nothing here reads the
database or the clock, so every lifecycle rule is tested without either.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

# Open phases bounded by pipeline_phase_timeout_seconds.
DEADLINE_PHASES = frozenset(
    {"requested", "preflighting", "validated", "retiring", "starting"}
)


# Once retirement starts the predecessor is gone; cancelling would leave nothing.
RETIRED_PREDECESSOR_PHASES = frozenset({"retiring", "starting", "awaiting_heartbeat"})


@dataclass(frozen=True)
class Transition:
    """The phase to enter and what to record with it.

    ``cancel`` sets the activation's cancel request. ``error`` replaces the
    recorded error when ``record_error`` is set, so ``None`` clears it.
    ``run_status`` is the run's new status, if it changes.
    """

    phase: str
    cancel: bool = False
    error: str | None = None
    record_error: bool = False
    run_status: str | None = None


def _cancelling(error: str | None = None, *, record_error: bool = False):
    return Transition("cancelling", cancel=True, error=error, record_error=record_error)


def cancel_refused(*, phase: str, retirement_started: bool) -> bool:
    """A cancel after retirement began would leave nothing running."""
    return retirement_started and phase in RETIRED_PREDECESSOR_PHASES


def rejected(error: str) -> Transition:
    """The activation cannot succeed: end it with the reason."""
    return _cancelling(error, record_error=True)


def phase_expired(
    phase: str, entered: datetime | None, now: datetime, budget_seconds: float
) -> bool:
    return (
        phase in DEADLINE_PHASES
        and entered is not None
        and now - entered >= timedelta(seconds=budget_seconds)
    )


def leased(
    phase: str,
    *,
    cancel_requested: bool,
    run_ended: bool,
    run_error: str | None,
    expired: bool,
    budget_seconds: float,
) -> Transition:
    """The phase a controller works on once it holds the lease."""
    if run_ended:
        return Transition(
            "cancelling",
            cancel=True,
            error=run_error,
            record_error=run_error is not None,
        )
    if cancel_requested:
        return Transition("cancelling")
    if expired:
        # A phase that cannot finish must not hold its claims and block
        # releases indefinitely; awaiting_heartbeat keeps its own deadline.
        return _cancelling(
            f"Activation did not finish {phase.replace('_', ' ')} within "
            f"{int(budget_seconds)} seconds",
            record_error=True,
        )
    if phase == "requested":
        return Transition("preflighting")
    return Transition(phase)


def preflighted(*, cancel_requested: bool) -> Transition:
    if cancel_requested:
        return Transition("cancelling", record_error=True)
    return Transition("validated", record_error=True)


def validated(*, cancel_requested: bool, has_predecessor: bool) -> Transition:
    if cancel_requested:
        return Transition("cancelling")
    return Transition("retiring" if has_predecessor else "starting")


def retiring(*, cancel_requested: bool) -> Transition | None:
    """Cancel before touching the predecessor, or None to retire it."""
    return Transition("cancelling") if cancel_requested else None


def retirement_refusal(
    *,
    retirement_started: bool,
    exists: bool,
    lifecycle_version: int | None,
    expected_version: int,
    desired_state: str | None,
    stop_requested: bool,
) -> str | None:
    """Why the predecessor may not be retired now, or None when it may."""
    if not retirement_started:
        if (
            not exists
            or lifecycle_version != expected_version
            or desired_state != "running"
            or stop_requested
        ):
            return "The predecessor changed after activation was requested"
        return None
    if exists and (
        lifecycle_version != expected_version + 1 or desired_state != "deleted"
    ):
        return "A newer lifecycle request superseded predecessor retirement"
    return None


def retired(*, cancel_requested: bool) -> Transition:
    if cancel_requested:
        return Transition("cancelling", record_error=True)
    return Transition("starting", record_error=True)


def started(
    *, cancel_requested: bool, run_live: bool, run_error: str | None
) -> Transition:
    """After the workload exists: wait for its heartbeat, or cancel it.

    The workload request is idempotent, so a controller that died after it
    and before this commit repeats it and arrives here with the same workload.
    """
    if not run_live:
        return _cancelling(
            run_error or "Successor execution ended during startup",
            record_error=True,
        )
    if cancel_requested:
        return Transition("cancelling", record_error=True)
    return Transition("awaiting_heartbeat", record_error=True, run_status="starting")


@dataclass(frozen=True)
class Heartbeat:
    """What the successor's service row says while the activation waits."""

    service_exists: bool
    run_ended: bool
    desired_running: bool
    stop_requested: bool
    failed: bool
    healthy: bool
    deadline_passed: bool


def verified(facts: Heartbeat) -> Transition | None:
    """The phase after a heartbeat check, or None to keep waiting."""
    if (
        not facts.service_exists
        or facts.run_ended
        or not facts.desired_running
        or facts.stop_requested
    ):
        return Transition("cancelling", cancel=True)
    if facts.failed:
        return _cancelling("Successor reported a failed runtime", record_error=True)
    if facts.healthy:
        return Transition("succeeded", record_error=True, run_status="running")
    if facts.deadline_passed:
        return _cancelling(
            "Successor did not report a healthy heartbeat before its startup deadline",
            record_error=True,
        )
    return None


def ended(*, error: str | None) -> Transition:
    """The terminal phase once a cancelled successor is gone."""
    return Transition("failed" if error else "cancelled")


def run_end_status(*, error: str | None) -> str:
    return "failed" if error else "cancelled"
