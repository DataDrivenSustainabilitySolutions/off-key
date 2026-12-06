"""Every activation lifecycle rule, decided from facts without a database."""

from datetime import UTC, datetime, timedelta

import pytest
from off_key_tactic_middleware.services.pipelines import (
    activation_transitions as transitions,
)
from off_key_tactic_middleware.services.pipelines.activation_transitions import (
    Heartbeat,
    Transition,
)

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)


def lease(phase="preflighting", **facts):
    return transitions.leased(
        phase,
        **{
            "cancel_requested": False,
            "run_ended": False,
            "run_error": None,
            "expired": False,
            "budget_seconds": 900,
        }
        | facts,
    )


def test_a_new_activation_starts_preflight_and_others_continue_where_they_are():
    assert lease("requested") == Transition("preflighting")
    assert lease("starting") == Transition("starting")


def test_an_ended_run_cancels_and_keeps_its_reason():
    assert lease(run_ended=True, run_error="Stopped") == Transition(
        "cancelling", cancel=True, error="Stopped", record_error=True
    )
    assert lease(run_ended=True) == Transition("cancelling", cancel=True)


def test_a_phase_past_its_budget_fails_once_and_a_requested_cancel_wins():
    assert lease("retiring", expired=True) == Transition(
        "cancelling",
        cancel=True,
        error="Activation did not finish retiring within 900 seconds",
        record_error=True,
    )
    assert lease(expired=True, cancel_requested=True) == Transition("cancelling")


@pytest.mark.parametrize(
    ("phase", "age", "expired"),
    [
        ("starting", 900, True),
        ("starting", 899, False),
        ("awaiting_heartbeat", 10_000, False),
    ],
)
def test_only_deadline_phases_expire(phase, age, expired):
    entered = NOW - timedelta(seconds=age)
    assert transitions.phase_expired(phase, entered, NOW, 900) is expired
    assert not transitions.phase_expired(phase, None, NOW, 900)


def test_validation_retires_a_predecessor_first():
    validated = transitions.validated
    assert validated(cancel_requested=False, has_predecessor=True).phase == "retiring"
    assert validated(cancel_requested=False, has_predecessor=False).phase == "starting"
    assert validated(cancel_requested=True, has_predecessor=True).phase == "cancelling"


def test_preflight_and_retirement_clear_the_last_error():
    for step in (transitions.preflighted, transitions.retired):
        assert step(cancel_requested=False).record_error
        assert step(cancel_requested=False).error is None
        assert step(cancel_requested=True).phase == "cancelling"
    assert transitions.retiring(cancel_requested=True) == Transition("cancelling")
    assert transitions.retiring(cancel_requested=False) is None


def retirement(**facts):
    return transitions.retirement_refusal(
        **{
            "retirement_started": False,
            "exists": True,
            "lifecycle_version": 3,
            "expected_version": 3,
            "desired_state": "running",
            "stop_requested": False,
        }
        | facts,
    )


def test_a_predecessor_is_retired_only_as_it_was_when_requested():
    assert retirement() is None
    for change in (
        {"exists": False},
        {"lifecycle_version": 4},
        {"desired_state": "stopped"},
        {"stop_requested": True},
    ):
        assert retirement(**change) == (
            "The predecessor changed after activation was requested"
        )


def test_a_retirement_in_progress_continues_unless_superseded():
    started = {"retirement_started": True, "desired_state": "deleted"}
    assert retirement(**started, lifecycle_version=4) is None
    assert retirement(**started, exists=False) is None
    assert retirement(**started, lifecycle_version=5) == (
        "A newer lifecycle request superseded predecessor retirement"
    )


def test_a_started_workload_waits_for_its_heartbeat_unless_its_run_ended():
    assert transitions.started(
        cancel_requested=False, run_live=True, run_error=None
    ) == Transition("awaiting_heartbeat", record_error=True, run_status="starting")
    assert transitions.started(
        cancel_requested=False, run_live=False, run_error=None
    ) == Transition(
        "cancelling",
        cancel=True,
        error="Successor execution ended during startup",
        record_error=True,
    )
    assert (
        transitions.started(cancel_requested=True, run_live=True, run_error=None).phase
        == "cancelling"
    )


def heartbeat(**facts):
    return transitions.verified(
        Heartbeat(
            **{
                "service_exists": True,
                "run_ended": False,
                "desired_running": True,
                "stop_requested": False,
                "failed": False,
                "healthy": False,
                "deadline_passed": False,
            }
            | facts
        )
    )


def test_a_heartbeat_check_succeeds_waits_or_cancels():
    assert heartbeat() is None
    assert heartbeat(healthy=True) == Transition(
        "succeeded", record_error=True, run_status="running"
    )
    assert heartbeat(failed=True, healthy=True).error == (
        "Successor reported a failed runtime"
    )
    assert "startup deadline" in heartbeat(deadline_passed=True).error
    for gone in (
        {"service_exists": False},
        {"run_ended": True},
        {"desired_running": False},
        {"stop_requested": True},
    ):
        assert heartbeat(**gone, healthy=True) == Transition("cancelling", cancel=True)


def test_a_cancelled_activation_ends_failed_only_with_a_reason():
    assert transitions.ended(error="boom").phase == "failed"
    assert transitions.ended(error=None).phase == "cancelled"
    assert transitions.run_end_status(error=None) == "cancelled"


def test_cancel_is_refused_once_the_predecessor_is_being_retired():
    assert transitions.cancel_refused(phase="starting", retirement_started=True)
    assert not transitions.cancel_refused(phase="starting", retirement_started=False)
    assert not transitions.cancel_refused(phase="validated", retirement_started=True)
    assert transitions.rejected("Inputs changed") == Transition(
        "cancelling", cancel=True, error="Inputs changed", record_error=True
    )
