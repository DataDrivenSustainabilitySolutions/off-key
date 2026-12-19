"""Recorded readings in, a replay's evidence out.

The host writes one line per tick. The chat needs far less: where the
component fired, what its numeric outputs and inputs looked like at chart
resolution, and how much fuel a tick burned. Everything taken from the lines
is the component's output, so text is cut short and numbers are checked.
"""

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

BUCKETS = 300
MAX_FIRED = 200
MAX_REASON = 300
PORT_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
NUMBERS = {"value", "features", "score", "p-value"}
EVENTS = {"event", "alarm"}
FAILED_AT = re.compile(r"at tick (\d+) \(time (-?\d+)\): (.*)", re.DOTALL)


def readings_csv(
    ports: Sequence[str],
    columns: Mapping[str, list[tuple[int, float]]],
    *,
    max_stale_ms: int | None = None,
) -> tuple[str, list[int]]:
    """A CSV with a row per time any input has a value; an empty cell is none.

    ``columns`` holds each port's (milliseconds, value) pairs. When
    ``max_stale_ms`` is given, each port holds its latest fresh value across
    ticks until it is older than ``max_stale_ms`` milliseconds. Returns the
    CSV and the tick times in order.
    """
    if max_stale_ms is not None and max_stale_ms < 0:
        raise ValueError("max_stale_ms must be zero or positive")
    by_time: dict[int, dict[str, float]] = {}
    for port in ports:
        for time, value in columns[port]:
            by_time.setdefault(time, {})[port] = value
    times = sorted(by_time)
    latest: dict[str, tuple[int, float]] = {}
    rows = ["time," + ",".join(ports)]
    for time in times:
        cells = by_time[time]
        if max_stale_ms is not None:
            for port, value in cells.items():
                latest[port] = (time, value)
            row_values = [
                repr(latest[port][1])
                if port in latest and time - latest[port][0] <= max_stale_ms
                else ""
                for port in ports
            ]
        else:
            row_values = [
                repr(cells[port]) if port in cells else "" for port in ports
            ]
        rows.append(f"{time}," + ",".join(row_values))
    return "\n".join(rows) + "\n", times


def failure(said: str | None) -> dict[str, Any] | None:
    """The tick a replay stopped at and why, from what the host said."""
    if said is None:
        return None
    found = FAILED_AT.search(said)
    if found is None:
        return {"tick": None, "time": None, "reason": said[:1000]}
    return {
        "tick": int(found.group(1)),
        "time": int(found.group(2)),
        "reason": found.group(3).strip()[:1000],
    }


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


class _Buckets:
    """Lowest and highest value per time bucket, over a fixed span."""

    def __init__(self, start: int, end: int):
        self.start = start
        self.width = max((end - start) // BUCKETS + 1, 1)
        self.cells: dict[int, list[float]] = {}

    def add(self, time: int, value: float) -> None:
        key = (time - self.start) // self.width
        cell = self.cells.get(key)
        if cell is None:
            self.cells[key] = [value, value]
        else:
            cell[0] = min(cell[0], value)
            cell[1] = max(cell[1], value)

    def series(self) -> list[tuple[int, float, float]]:
        return [
            (self.start + key * self.width, low, high)
            for key, (low, high) in sorted(self.cells.items())
        ]


def _fired(time: int, port: str, value: Mapping[str, Any]) -> dict[str, Any]:
    reason = value.get("reason")
    return {
        "time": time,
        "port": port,
        "reason": str(reason)[:MAX_REASON] if reason is not None else "",
        "strength": _number(value.get("strength")),
    }


def _fuel(used: list[int], buckets: _Buckets, budget: int) -> dict[str, Any] | None:
    if not used:
        return None
    ordered = sorted(used)
    return {
        "median": ordered[len(ordered) // 2],
        "p99": ordered[min(len(ordered) - 1, (len(ordered) * 99) // 100)],
        "max": ordered[-1],
        "budget": budget,
        "series": [(time, int(high)) for time, _, high in buckets.series()],
    }


def summarize(
    card: Mapping[str, Any],
    columns: Mapping[str, list[tuple[int, float]]],
    times: Sequence[int],
    lines: Sequence[Mapping[str, Any]],
    budget: int,
) -> dict[str, Any]:
    """What the replay card shows, from the inputs and the host's lines."""
    start, end = (times[0], times[-1]) if times else (0, 0)
    inputs: dict[str, Any] = {}
    for port, values in columns.items():
        buckets = _Buckets(start, end)
        for time, value in values:
            buckets.add(time, value)
        inputs[port] = buckets.series()
    kinds = {
        str(port.get("name")): port.get("type")
        for port in card.get("outputs") or ()
        if isinstance(port, Mapping)
    }
    numeric = {
        name: _Buckets(start, end) for name, kind in kinds.items() if kind in NUMBERS
    }
    fired: list[dict[str, Any]] = []
    fired_count = 0
    fuel: list[int] = []
    fuel_buckets = _Buckets(start, end)
    for line in lines:
        time, outputs, used = line.get("time"), line.get("outputs"), line.get("fuel")
        if not isinstance(time, int) or not isinstance(outputs, Mapping):
            continue
        if isinstance(used, int) and not isinstance(used, bool):
            fuel.append(used)
            fuel_buckets.add(time, used)
        for name, value in outputs.items():
            if name in numeric and (number := _number(value)) is not None:
                numeric[name].add(time, number)
            elif kinds.get(name) in EVENTS and isinstance(value, Mapping):
                fired_count += 1
                if len(fired) < MAX_FIRED:
                    fired.append(_fired(time, name, value))
    return {
        "fired": fired,
        "fired_count": fired_count,
        "inputs": inputs,
        "outputs": {name: buckets.series() for name, buckets in numeric.items()},
        "fuel": _fuel(fuel, fuel_buckets, budget),
    }
