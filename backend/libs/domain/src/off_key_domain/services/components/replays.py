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
            row_values = [repr(cells[port]) if port in cells else "" for port in ports]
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


def _fired(
    time: int,
    port: str,
    value: Mapping[str, Any],
    *,
    attributions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    reason = value.get("reason")
    record: dict[str, Any] = {
        "time": time,
        "port": port,
        "reason": str(reason)[:MAX_REASON] if reason is not None else "",
        "strength": _number(value.get("strength")),
    }
    if attributions:
        record["attributions"] = attributions
    return record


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


def _evaluate_labels(
    fired_times: Sequence[int], labels: Sequence[tuple[int, int]]
) -> dict[str, Any]:
    caught = 0
    delays: list[float] = []
    matched_times: set[int] = set()
    for start_ms, end_ms in labels:
        hits = [t for t in fired_times if start_ms <= t <= end_ms]
        if hits:
            caught += 1
            delays.append(round((hits[0] - start_ms) / 1000.0, 3))
            matched_times.update(hits)
    total = len(labels)
    false_firings = sum(1 for t in fired_times if t not in matched_times)
    true_firings = len(fired_times) - false_firings
    return {
        "total_labels": total,
        "caught": caught,
        "missed": total - caught,
        "false_firings": false_firings,
        "detection_delays_seconds": delays,
        "precision": round(true_firings / len(fired_times), 4) if fired_times else None,
        "recall": round(caught / total, 4) if total else None,
    }


def _event_ports(header: Mapping[str, Any]) -> set[str]:
    return {
        port["id"]
        for port in header.get("ports") or ()
        if isinstance(port, Mapping)
        and port.get("type") in EVENTS
        and isinstance(port.get("id"), str)
    }


def _reading_target(input_id: str, lane: int, raw: Any, width: int) -> str:
    if isinstance(raw, Mapping):
        parts = [
            str(raw.get(key) or "").strip()
            for key in ("source", "entity", "field")
            if str(raw.get(key) or "").strip()
        ]
        if parts:
            return "/".join(parts)
    return input_id if width == 1 else f"{input_id}[{lane}]"


def _input_targets(
    graph: Mapping[str, Any],
    bindings: Mapping[str, Sequence[str]] | None,
) -> dict[str, list[str]]:
    targets: dict[str, list[str]] = {}
    for item in graph.get("inputs") or ():
        if not isinstance(item, Mapping):
            continue
        input_id = item.get("id")
        if not isinstance(input_id, str) or not input_id:
            continue
        bound = bindings.get(input_id) if bindings else None
        if bound:
            targets[input_id] = [str(ref) for ref in bound]
            continue
        readings = item.get("readings")
        if isinstance(readings, Sequence) and not isinstance(readings, str | bytes):
            width = len(readings)
            targets[input_id] = [
                _reading_target(input_id, lane, entry, width)
                for lane, entry in enumerate(readings)
            ]
        else:
            targets[input_id] = [_reading_target(input_id, 0, item.get("reading"), 1)]
    return targets


def _wire_parents(graph: Mapping[str, Any]) -> dict[str, str]:
    parent_of: dict[str, str] = {}
    for wire in graph.get("wires") or ():
        if not isinstance(wire, Mapping):
            continue
        src, dst = wire.get("from"), wire.get("to")
        if isinstance(src, str) and isinstance(dst, str):
            parent_of.setdefault(dst.split(".", 1)[0], src.split(".", 1)[0])
    return parent_of


def _node_input_targets(
    graph: Mapping[str, Any] | None,
    bindings: Mapping[str, Sequence[str]] | None,
) -> dict[str, list[str]]:
    """Map each graph node id to its ordered upstream sensor target identifiers."""
    if not isinstance(graph, Mapping):
        return {}
    input_targets = _input_targets(graph, bindings)
    parent_of = _wire_parents(graph)
    resolved: dict[str, list[str]] = {}
    for node in parent_of:
        cur = node
        seen: set[str] = set()
        while cur in parent_of and cur not in seen:
            seen.add(cur)
            cur = parent_of[cur]
        if cur in input_targets:
            resolved[node] = list(input_targets[cur])
    return resolved


def _extract_tick_attributions(
    raw: Any, node_targets: Mapping[str, list[str]]
) -> tuple[float, list[dict[str, Any]]] | None:
    """Normalize the highest-scoring attributed node on one recording tick."""
    if not isinstance(raw, list):
        return None
    best: tuple[float, list[dict[str, Any]]] | None = None
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        node = item.get("node")
        score = _number(item.get("score"))
        raw_features = item.get("feature_scores")
        if (
            not isinstance(node, str)
            or score is None
            or not isinstance(raw_features, list)
            or not raw_features
        ):
            continue
        targets = node_targets.get(node, [])
        cleaned: list[tuple[str, float]] = []
        for lane, raw_val in enumerate(raw_features[:64]):
            parsed = _number(raw_val)
            val = max(0.0, parsed) if parsed is not None else 0.0
            target = targets[lane] if lane < len(targets) else f"{node}[{lane}]"
            cleaned.append((target, val))
        total = sum(val for _, val in cleaned)
        count = len(cleaned)
        cleaned.sort(key=lambda pair: -pair[1])
        normalized = [
            {
                "target": target,
                "score": round(val, 6),
                "share": round((val / total) if total > 0 else (1.0 / count), 4),
            }
            for target, val in cleaned
        ]
        if best is None or score > best[0]:
            best = (score, normalized)
    return best


def _stopped_failure(stop: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "tick": stop.get("tick") if isinstance(stop.get("tick"), int) else None,
        "time": stop.get("time") if isinstance(stop.get("time"), int) else None,
        "reason": str(stop.get("reason") or "Graph stopped")[:1000],
    }


def _tick_firings(
    time: int,
    ports: Mapping[str, Any],
    event_ports: set[str],
    attributions: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for port_id, value in ports.items():
        if not isinstance(value, Mapping):
            continue
        if event_ports and port_id not in event_ports:
            continue
        if not event_ports and "reason" not in value and "strength" not in value:
            continue
        records.append(_fired(time, str(port_id), value, attributions=attributions))
    return records


def summarize_graph(
    lines: Sequence[Mapping[str, Any]],
    *,
    labels: Sequence[tuple[int, int]] | None = None,
    graph: Mapping[str, Any] | None = None,
    bindings: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Summarize `aberration-host record` JSONL lines and optional label intervals."""
    event_ports: set[str] = set()
    node_targets = _node_input_targets(graph, bindings)
    ticks = 0
    fired: list[dict[str, Any]] = []
    fired_times: list[int] = []
    fired_count = 0
    stopped_failure: dict[str, Any] | None = None
    peak_score: float | None = None
    peak_attributions: list[dict[str, Any]] = []

    for line in lines:
        if line.get("format") == "aberration.recording/1":
            event_ports = _event_ports(line)
            continue
        if isinstance(line.get("stopped"), Mapping):
            stopped_failure = _stopped_failure(line["stopped"])
            continue
        time = line.get("time")
        ports = line.get("ports")
        if not isinstance(time, int) or not isinstance(ports, Mapping):
            continue
        ticks += 1
        tick_attr = _extract_tick_attributions(line.get("attributions"), node_targets)
        if tick_attr is not None and (peak_score is None or tick_attr[0] > peak_score):
            peak_score, peak_attributions = tick_attr
        events = _tick_firings(
            time, ports, event_ports, tick_attr[1] if tick_attr is not None else None
        )
        for event in events:
            fired_count += 1
            fired_times.append(time)
            if len(fired) < MAX_FIRED:
                fired.append(event)

    return {
        "ticks": ticks,
        "fired": fired,
        "fired_count": fired_count,
        "stopped": stopped_failure,
        "label_evaluation": _evaluate_labels(fired_times, labels) if labels else None,
        "peak_attributions": peak_attributions,
    }
