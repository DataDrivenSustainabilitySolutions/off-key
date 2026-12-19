"""What aberrant itself gives for the built-ins ported from it.

Run with aberrant installed (https://github.com/OliverHennhoefer/aberrant):

    python3 aberrant_reference.py

It reads readings.csv and oven-unit.csv, which reference.py writes, and
writes the outputs of aberrant's MovingMAD and HalfSpaceTrees on them,
scoring each value before learning it, as a monitor does. A gap is skipped:
nothing is scored or learned. Before a detector is ready it gives nothing,
where aberrant gives 0.0.
"""

import csv
import json
from pathlib import Path

from aberrant.model.forest import HalfSpaceTrees
from aberrant.model.stat import MovingMAD

HERE = Path(__file__).parent


def read(name):
    with open(HERE / name) as file:
        rows = list(csv.reader(file))
    header, body = rows[0], rows[1:]
    return header[1:], [
        (int(row[0]), [None if cell == "" else float(cell) for cell in row[1:]])
        for row in body
    ]


def prequential(model, values):
    """Score, then learn, each value; None where there is a gap."""
    if values is None:
        return None
    x = {f"f{i}": v for i, v in enumerate(values)}
    score = model.score_one(x) if model.readiness.ready else None
    model.learn_one(x)
    return score


def moving_mad(window_size):
    _, rows = read("readings.csv")
    model = MovingMAD(window_size=window_size)
    with open(HERE / f"moving-mad.window-{window_size}.jsonl", "w") as file:
        for time, (x,) in rows:
            score = prequential(model, None if x is None else [x])
            file.write(json.dumps({"time": time, "outputs": {"score": score}}) + "\n")


def oven_detectors():
    """The recording of graphs/oven-detectors.json."""
    _, rows = read("oven-unit.csv")
    mads = [MovingMAD(window_size=64) for _ in range(2)]
    trees = HalfSpaceTrees(n_trees=10, height=8, window_size=250, seed=42)
    lines = [
        {
            "format": "aberration.recording/1",
            "host": "0.1.0",
            "every": 250,
            "from": rows[0][0],
            "to": rows[-1][0],
            "ticks": len(rows),
        }
    ]
    for time, values in rows:
        mad = [
            prequential(model, None if v is None else [v])
            for model, v in zip(mads, values)
        ]
        joint = None if any(v is None for v in values) else values
        lines.append(
            {
                "time": time,
                "ports": {
                    "unit": values,
                    "mad.score": mad,
                    "trees.score": prequential(trees, joint),
                },
            }
        )
    with open(HERE / "oven-detectors.recording.jsonl", "w") as file:
        file.writelines(json.dumps(line) + "\n" for line in lines)


if __name__ == "__main__":
    moving_mad(64)
    oven_detectors()
