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


def main():
    rows = readings()
    with open(HERE / "readings.csv", "w") as file:
        file.write("time,x\n")
        file.writelines(f"{time},{'' if x is None else x}\n" for time, x in rows)
    write("rolling-mean.size-10.jsonl", rows, rolling_mean(rows, 10))
    write("zscore-rule.size-30.jsonl", rows, zscore_rule(rows, 30, 3.0))


if __name__ == "__main__":
    main()
