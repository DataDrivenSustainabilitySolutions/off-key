"""Replaying a design over a file without the stack: the same results as the
worker's replay, with read-only probes and pluggable measurements."""

import io
import json
import math

import pytest
from off_key_core.models.dojo_runs import BoundSeries, bind_dataset
from off_key_core.models.pipelines import compile_pipeline
from off_key_core.schemas.dojo import RunAlignment
from off_key_mqtt_radar.dojo import local
from off_key_mqtt_radar.dojo.local import TRACE_COLUMNS, replay_csv
from off_key_mqtt_radar.dojo.replay import ENGINE, Replay, detection_config

from tests.support.pipelines import chained

T0 = 1_700_000_000
POINTS = 240


def value(index: int) -> float:
    return math.sin(index / 5) + (6.0 if 150 <= index < 156 else 0.0)


def body(points: int = POINTS, column: str = "value") -> str:
    rows = "\n".join(f"{T0 + 60 * i},{value(i)}" for i in range(points))
    return f"time,{column}\n{rows}\n"


def design():
    return chained(slots=("value",))


class Peaks:
    """A measurement from outside the Dojo: the largest score seen."""

    def __init__(self):
        self.peak = None

    def update(self, row):
        if row["score"] is not None:
            self.peak = max(self.peak or row["score"], row["score"])

    def result(self):
        return {"peak": self.peak}


def test_a_file_replays_exactly_as_the_worker_replays():
    trace = io.StringIO()
    run = replay_csv(design(), io.StringIO(body()), trace)
    compiled = compile_pipeline(design())
    execution = bind_dataset(
        compiled.definition,
        {"value": BoundSeries(id="value", position=0, name="value", unit=None)},
        run_id="worker",
    )
    worker = Replay(detection_config(execution, RunAlignment(), 1024))
    try:
        expected = [
            worker.step(execution.bindings[0].accepted_topic, T0 + 60 * i, value(i))
            for i in range(POINTS)
        ]
    finally:
        worker.close()
    lines = trace.getvalue().splitlines()
    assert lines[0] == ",".join(TRACE_COLUMNS)
    rows = [line.split(",") for line in lines[1:]]
    assert len(rows) == run.results == len([item for item in expected if item])
    scores = [float(row[3]) if row[3] else None for row in rows]
    assert scores == [item.score for item in expected if item]
    assert run.alarms == worker.alarm_count > 0
    assert run.design_fingerprint == execution.fingerprint
    assert run.engine == ENGINE
    assert run.measurements["shares.alarms"] == run.alarms
    assert run.measurements["episodes.alarm_episodes"] >= 1


def test_probes_read_state_after_each_result_and_name_what_exists():
    trace = io.StringIO()
    replay_csv(
        design(),
        io.StringIO(body()),
        trace,
        probes=["service.processed_count", "service.threshold"],
        measurements=[],
    )
    lines = trace.getvalue().splitlines()
    assert lines[0].endswith(",service.processed_count,service.threshold")
    counts = [int(line.split(",")[7]) for line in lines[1:]]
    assert counts == list(range(1, POINTS + 1))
    # The threshold is set once the design is calibrated.
    assert lines[-1].split(",")[8] != ""
    with pytest.raises(ValueError, match=r"this design has .*detector.*service"):
        replay_csv(design(), io.StringIO(body()), probes=["nothing.here"])
    with pytest.raises(ValueError, match="dunder"):
        replay_csv(design(), io.StringIO(body()), probes=["service.__class__"])


def test_a_measurement_can_come_from_anywhere():
    run = replay_csv(
        design(),
        io.StringIO(body()),
        measurements=[f"{__name__}:Peaks", "scores"],
    )
    assert (
        run.measurements["tests.radar.test_dojo_local:Peaks.peak"]
        == (run.measurements["scores.score_max"])
    )
    with pytest.raises(ValueError, match="No measurement 'nope'"):
        replay_csv(design(), io.StringIO(body()), measurements=["nope"])


def test_inputs_bind_by_name_or_say_what_the_file_has():
    run = replay_csv(
        design(), io.StringIO(body(column="power")), bindings={"value": "power"}
    )
    assert run.results == POINTS
    # One slot and one column bind on their own.
    assert replay_csv(design(), io.StringIO(body(column="power"))).results == POINTS
    two = chained(slots=("a", "b"))
    with pytest.raises(ValueError, match=r"missing \['a', 'b'\].*\['power'\]"):
        replay_csv(two, io.StringIO(body(column="power")))
    with pytest.raises(ValueError, match="earlier than the row before"):
        replay_csv(design(), io.StringIO(f"time,value\n{T0},1\n{T0 - 1},2\n"))


def test_the_command_writes_the_trace_and_prints_a_summary(tmp_path, capsys):
    design_file = tmp_path / "design.json"
    design_file.write_text(json.dumps({"definition": design().model_dump(mode="json")}))
    data = tmp_path / "data.csv"
    data.write_text(body())
    trace = tmp_path / "trace.csv"
    code = local.main(
        [
            str(design_file),
            str(data),
            "--trace",
            str(trace),
            "--probe",
            "service.threshold",
        ]
    )
    summary = json.loads(capsys.readouterr().out)
    assert code == 0
    assert summary["points"] == POINTS and summary["alarms"] > 0
    assert "shares.alarm_share" in summary["measurements"]
    assert trace.read_text().splitlines()[0].endswith(",service.threshold")
    assert local.main([str(design_file), str(data), "--probe", "x.y"]) == 2
    assert "No probe 'x.y'" in capsys.readouterr().err
