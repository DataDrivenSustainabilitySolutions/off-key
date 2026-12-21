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


def test_a_reply_shows_the_component_it_wrote_and_then_its_replay():
    shown = Shown()
    shown.saw(
        "write_component", {"name": "drift"}, {"id": "sha256:a", "stage": "draft"}
    )
    assert shown.parts("Built.")[-1] == {
        "type": "component",
        "component_id": "sha256:a",
    }
    shown.saw(
        "replay_component",
        {"component_id": "sha256:a"},
        {"id": "r1", "component_id": "sha256:a", "passed": True},
    )
    parts = shown.parts("It fired twice.")
    assert parts[-2:] == [
        {"type": "component", "component_id": "sha256:a"},
        {"type": "replay", "component_id": "sha256:a", "replay_id": "r1"},
    ]
    MessageCreate.model_validate({"parts": parts})


def test_a_reply_keeps_what_it_wrote_when_it_replays_another_version():
    shown = Shown()
    shown.saw("write_component", {"name": "drift"}, {"id": "sha256:b"})
    shown.saw("replay_component", {"component_id": "sha256:a"}, {"id": "r1"})
    assert shown.parts("Both.")[-2:] == [
        {"type": "component", "component_id": "sha256:b"},
        {"type": "replay", "component_id": "sha256:a", "replay_id": "r1"},
    ]


def test_the_model_reads_which_component_and_replay_were_shown():
    message = DesignMessage(
        parts=[
            {"type": "component", "component_id": "sha256:a"},
            {"type": "replay", "component_id": "sha256:a", "replay_id": "r1"},
        ]
    )
    assert said(message) == (
        "[Component shown: sha256:a]\n[Replay shown: r1 of sha256:a]"
    )


def test_references_part_round_trips_through_shown_and_said():
    shown = Shown()
    err = shown.attach(
        {
            "references": [
                {
                    "kind": "monitor",
                    "id": "mon-1",
                    "label": "Oven guard",
                    "start": "2026-12-20T00:00:00Z",
                    "end": "2026-12-21T00:00:00Z",
                },
                {"kind": "health", "id": "current"},
            ]
        }
    )
    assert err is None
    parts = shown.parts("Checked both.")
    MessageCreate.model_validate({"parts": parts})
    assert parts[-1] == {
        "type": "references",
        "references": [
            {
                "kind": "monitor",
                "id": "mon-1",
                "label": "Oven guard",
                "start": "2026-12-20T00:00:00Z",
                "end": "2026-12-21T00:00:00Z",
            },
            {"kind": "health", "id": "current"},
        ],
    }
    message = DesignMessage(parts=parts)
    expected = (
        "[Referenced: monitor:mon-1 "
        "(Oven guard, 2026-12-20T00:00:00Z..2026-12-21T00:00:00Z), health:current]"
    )
    assert expected in said(message)


def test_graph_part_merges_save_graph_and_replay_graph_and_formats_in_said():
    graph_doc = {
        "format": "aberration.graph/1",
        "title": "Oven guard",
        "inputs": [
            {"id": "zones", "readings": [{"source": "s", "entity": "e", "field": "f"}]}
        ],
        "nodes": [{"id": "spread", "component": "spread@1", "settings": {}}],
        "wires": [{"from": "zones", "to": "spread.values"}],
    }
    shown = Shown()
    shown.saw(
        "save_graph",
        {"name": "Oven guard", "graph": graph_doc},
        {
            "id": "g-oven",
            "name": "Oven guard",
            "graph": graph_doc,
            "layout": {"zones": {"x": 40, "y": 80}},
        },
    )
    shown.saw(
        "replay_graph",
        {
            "graph": graph_doc,
            "bindings": {"zones": ["oven/z1", "oven/z2"]},
            "dataset_id": "ds-1",
        },
        {
            "ticks": 1440,
            "passed": True,
            "start": "2026-12-19T00:00:00Z",
            "end": "2026-12-20T00:00:00Z",
            "fired_count": 3,
            "fired_per_day": 3.0,
            "label_evaluation": {
                "total_labels": 4,
                "caught": 3,
                "missed": 1,
                "false_firings": 0,
                "precision": 1.0,
                "recall": 0.75,
                "detection_delays_seconds": [12.0, 18.0, 24.0],
            },
        },
    )
    parts = shown.parts("Saved and replayed the oven guard.")
    MessageCreate.model_validate({"parts": parts})
    graph_part = next(part for part in parts if part["type"] == "graph")
    assert graph_part["saved_graph_id"] == "g-oven"
    assert graph_part["name"] == "Oven guard"
    assert graph_part["bindings"] == {"zones": ["oven/z1", "oven/z2"]}
    assert graph_part["layout"] == {"zones": {"x": 40, "y": 80}}
    assert graph_part["replay"]["ticks"] == 1440
    assert graph_part["replay"]["fired_count"] == 3
    assert graph_part["replay"]["label_evaluation"]["recall"] == 0.75

    message = DesignMessage(parts=parts)
    assert (
        "[Graph shown: Oven guard (1 step, saved_graph_id g-oven, fired 3 times)]"
        in said(message)
    )
