from off_key_api_gateway.api.assistant import Shown, said
from off_key_core.db.conversations import DesignMessage
from off_key_core.schemas.conversations import MAX_STEPS, MessageCreate


def test_a_reply_lists_the_tools_it_called_in_order_above_its_text():
    shown = Shown()
    shown.called("find_alarms", {"since": "2026-03-01T00:00:00Z"}, failed=False)
    shown.called("profile_reading", {"reading_id": "pump/flow"}, failed=False)
    shown.called("get_monitor", {"monitor_id": "gone"}, failed=True)
    parts = shown.parts("Two alarms, both on the pump.")
    assert parts[0] == {
        "type": "steps",
        "steps": [
            {"tool": "find_alarms"},
            {"tool": "profile_reading", "reading_id": "pump/flow"},
            {"tool": "get_monitor", "failed": True},
        ],
    }
    MessageCreate.model_validate({"parts": parts})


def test_a_long_run_keeps_its_first_steps():
    shown = Shown()
    for _ in range(MAX_STEPS + 5):
        shown.called("get_values", {"reading_id": "pump/flow"}, failed=False)
    assert len(shown.parts("Done.")[0]["steps"]) == MAX_STEPS


def test_a_reply_without_tools_has_no_steps():
    assert [part["type"] for part in Shown().parts("Hello.")] == ["text"]


def test_the_model_reads_steps_as_a_count():
    message = DesignMessage(
        parts=[
            {"type": "steps", "steps": [{"tool": "find_alarms"}]},
            {"type": "text", "text": "Done."},
        ]
    )
    assert said(message) == "[Tools called: 1]\nDone."
