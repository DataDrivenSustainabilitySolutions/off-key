"""Unit tests for multi-node component-graph replay summarization and label scoring."""

from off_key_domain.services.components.replays import summarize_graph


def test_summarize_graph_counts_event_firings_and_evaluates_labels():
    lines = [
        {
            "format": "aberration.recording/1",
            "ports": [
                {"id": "x", "type": "value"},
                {"id": "score.out", "type": "score"},
                {"id": "rule.alarm", "type": "alarm"},
            ],
        },
        {
            "tick": 0,
            "time": 10_000,
            "ports": {"x": 1.0, "score.out": 0.2, "rule.alarm": None},
        },
        {
            "tick": 1,
            "time": 20_000,
            "ports": {
                "x": 9.0,
                "score.out": 4.5,
                "rule.alarm": {"reason": "high z-score", "strength": 4.5},
            },
        },
        {
            "tick": 2,
            "time": 30_000,
            "ports": {
                "x": 1.0,
                "score.out": 3.2,
                "rule.alarm": {"reason": "false alarm", "strength": 3.2},
            },
        },
    ]
    summary = summarize_graph(lines, labels=[(18_000, 25_000), (40_000, 50_000)])
    assert summary["ticks"] == 3
    assert summary["fired_count"] == 2
    assert summary["stopped"] is None
    assert [item["port"] for item in summary["fired"]] == ["rule.alarm", "rule.alarm"]
    assert summary["label_evaluation"] == {
        "total_labels": 2,
        "caught": 1,
        "missed": 1,
        "false_firings": 1,
        "detection_delays_seconds": [2.0],
        "precision": 0.5,
        "recall": 0.5,
    }


def test_summarize_graph_captures_stopped_failure():
    lines = [
        {"format": "aberration.recording/1", "ports": []},
        {"tick": 0, "time": 1000, "ports": {}},
        {
            "stopped": {
                "node": "rule",
                "tick": 1,
                "time": 2000,
                "reason": "fuel exhausted",
            }
        },
    ]
    summary = summarize_graph(lines)
    assert summary["ticks"] == 1
    assert summary["stopped"] == {
        "tick": 1,
        "time": 2000,
        "reason": "fuel exhausted",
    }
