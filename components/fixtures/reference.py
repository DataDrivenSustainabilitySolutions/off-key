"""Recorded-looking readings and what the built-in components should give.

`python3 reference.py` writes readings.csv (a temperature at 1 Hz with noise,
a slow wave, a spike, a gap and a step) and the outputs a plain Python
version of each built-in component gives on it, so the Rust ports can be
checked against an independent implementation.
"""

import json
import math
import random
from pathlib import Path

HERE = Path(__file__).parent


def readings(n=2000, start=1_766_000_000_000):
    rng = random.Random(7)
    rows = []
    for i in range(n):
        x = 41.0 + 0.8 * math.sin(i / 120) + rng.gauss(0, 0.15)
        if i == 900:
            x += 4.0
        if i >= 1500:
            x += 1.5
        rows.append((start + 1000 * i, None if 1200 <= i < 1210 else round(x, 4)))
    return rows


def second_readings(n=2000, start=1_766_000_000_000):
    """A second reading of the same oven: another wave, a drop and its own gap."""
    rng = random.Random(8)
    rows = []
    for i in range(n):
        y = 20.0 + 0.5 * math.cos(i / 80) + rng.gauss(0, 0.1)
        if i == 1300:
            y -= 3.0
        rows.append((start + 1000 * i, None if 400 <= i < 406 else round(y, 4)))
    return rows


def rolling_mean(rows, size):
    window, out = [], []
    for _, x in rows:
        if x is None:
            out.append({"mean": None})
            continue
        window = (window + [x])[-size:]
        out.append({"mean": math.fsum(window) / size if len(window) == size else None})
    return out


def zscore_rule(rows, size, threshold):
    window, out = [], []
    for _, x in rows:
        if x is None:
            out.append({"fired": None})
            continue
        fired = None
        if len(window) == size:
            mean = sum(window) / size
            deviation = math.sqrt(sum((v - mean) ** 2 for v in window) / (size - 1))
            z = (x - mean) / deviation
            if abs(z) > threshold:
                fired = {"strength": z}
        window = (window + [x])[-size:]
        out.append({"fired": fired})
    return out


def write(name, rows, outputs):
    with open(HERE / name, "w") as file:
        file.writelines(
            json.dumps({"time": time, "outputs": output}) + "\n"
            for (time, _), output in zip(rows, outputs)
        )


def unit(x, low, high):
    return None if x is None else round((x - low) / (high - low), 6)


def cell(x):
    return "" if x is None else x


def smooth_then_spike(series, start, to):
    """The recording of graphs/smooth-then-spike.json: a rolling mean of 10
    on each of two readings, and a z-score rule of 30 on each mean."""
    header = {
        "format": "aberration.recording/1",
        "host": "0.1.0",
        "every": 250,
        "from": start,
        "to": to,
        "ticks": len(series[0]),
    }
    means = [rolling_mean(rows, 10) for rows in series]
    fired = [
        zscore_rule([(time, m["mean"]) for (time, _), m in zip(rows, mean)], 30, 3.0)
        for rows, mean in zip(series, means)
    ]
    lines = [header]
    for t, (time, _) in enumerate(series[0]):
        lines.append(
            {
                "time": time,
                "ports": {
                    "temp": [rows[t][1] for rows in series],
                    "smooth.mean": [mean[t]["mean"] for mean in means],
                    "spike.fired": [f[t]["fired"] for f in fired],
                },
            }
        )
    return lines


def write_lines(name, lines):
    with open(HERE / name, "w") as file:
        file.writelines(json.dumps(line) + "\n" for line in lines)


def main():
    rows = readings()
    with open(HERE / "readings.csv", "w") as file:
        file.write("time,x\n")
        file.writelines(f"{time},{cell(x)}\n" for time, x in rows)
    write("rolling-mean.size-10.jsonl", rows, rolling_mean(rows, 10))
    write("zscore-rule.size-30.jsonl", rows, zscore_rule(rows, 30, 3.0))

    second = second_readings()
    with open(HERE / "oven.csv", "w") as file:
        file.write("time,temp[0],temp[1]\n")
        file.writelines(
            f"{time},{cell(x)},{cell(y)}\n" for (time, x), (_, y) in zip(rows, second)
        )
    # The same two readings scaled into 0 to 1 by fixed bounds, for
    # detectors such as half-space trees that expect unit features.
    with open(HERE / "oven-unit.csv", "w") as file:
        file.write("time,unit[0],unit[1],door\n")
        file.writelines(
            f"{time},{cell(unit(x, 38, 48))},{cell(unit(y, 15, 22))},{cell(unit(y, 15, 22))}\n"
            for (time, x), (_, y) in zip(rows, second)
        )
    lines = smooth_then_spike([rows, second], rows[0][0], rows[-1][0])
    write_lines("smooth-then-spike.recording.jsonl", lines)
    # With 5,000 fuel a tick, judging a value fits (at most about 3,100) but
    # writing the reason for the first event (tick 56, the first reading)
    # does not (more than 7,000), so the budget sits well between the two.
    tick = 56
    assert lines[1 + tick]["ports"]["spike.fired"][0] is not None
    failure = {"node": "spike", "instance": 0, "tick": tick, "time": rows[tick][0]}
    write_lines(
        "smooth-then-spike.fuel-5000.recording.jsonl",
        lines[: 1 + tick] + [{"failure": failure}],
    )


if __name__ == "__main__":
    main()
