"""Replay a design over a file in process, without the stack.

``python -m off_key_mqtt_radar.dojo.local design.json data.csv`` runs a design
the way the Dojo worker does, through the same alignment, learning and
scoring, but reads a CSV file and writes the trace to a file instead of a
database. Coding agents and tests can run experiments with it anywhere.

The data file has the time in its first column, as ISO 8601 or seconds since
the epoch, and one numeric series per further column; rows must be in time
order. It is read a row at a time and the trace is written a row at a time,
so recordings of millions of values fit.

Each trace row holds what a stored run holds: sequence, time, phase, score,
threshold, alarm and whether the learning policy withheld it. Two things go
beyond a stored run:

- **Probes** read a step's state after each result, read-only, by path:
  ``<step id>.<attribute>[.<attribute>...]`` reads a learned step or a
  detector of the design, and ``service.<attribute>...`` the detection service
  itself, such as ``service.threshold``. A value that is no number is written
  as text.
- **Measurements** see every trace row and report numbers at the end. A
  measurement is named ``package.module:factory``; the factory takes no
  arguments and returns an object with ``update(row)`` and ``result()``, where
  ``row`` is the trace row as a dict and ``result()`` returns a dict of
  numbers. The built-in ones are in ``MEASUREMENTS``.
"""

import argparse
import csv
import importlib
import json
import logging
import math
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TextIO

from off_key_core.models.dojo_runs import BoundSeries, bind_dataset
from off_key_core.models.pipelines import compile_pipeline
from off_key_core.schemas.dojo import RunAlignment
from off_key_core.schemas.pipelines import PipelineDefinition

from .replay import ENGINE, Replay, ReplayResult, detection_config

TRACE_COLUMNS = (
    "sequence",
    "timestamp",
    "phase",
    "score",
    "threshold",
    "alarm",
    "withheld",
)
SERVICE = "service"
DEFAULT_MEMORY_MB = 1024


class Measurement(Protocol):
    def update(self, row: dict[str, Any]) -> None: ...

    def result(self) -> dict[str, float | None]: ...


@dataclass
class Shares:
    """How many results alarmed and were withheld, and their shares of the
    scored ones."""

    results: int = 0
    scored: int = 0
    alarms: int = 0
    withheld: int = 0

    def update(self, row: dict[str, Any]) -> None:
        self.results += 1
        if row["score"] is not None:
            self.scored += 1
            self.alarms += bool(row["alarm"])
            self.withheld += bool(row["withheld"])

    def result(self) -> dict[str, float | None]:
        share = (lambda count: count / self.scored) if self.scored else None
        return {
            "results": self.results,
            "scored": self.scored,
            "alarms": self.alarms,
            "alarm_share": share(self.alarms) if share else None,
            "withheld": self.withheld,
            "withheld_share": share(self.withheld) if share else None,
        }


@dataclass
class Episodes:
    """Stretches of alarms in a row: how many, and their longest."""

    episodes: int = 0
    longest: int = 0
    _run: int = 0

    def update(self, row: dict[str, Any]) -> None:
        if row["alarm"]:
            self._run += 1
            self.episodes += self._run == 1
            self.longest = max(self.longest, self._run)
        else:
            self._run = 0

    def result(self) -> dict[str, float | None]:
        return {"alarm_episodes": self.episodes, "longest_alarm_episode": self.longest}


@dataclass
class ScoreSummary:
    """The scores' mean, spread, lowest and highest."""

    count: int = 0
    _mean: float = 0.0
    _squares: float = 0.0
    low: float = math.inf
    high: float = -math.inf

    def update(self, row: dict[str, Any]) -> None:
        score = row["score"]
        if score is None:
            return
        self.count += 1
        delta = score - self._mean
        self._mean += delta / self.count
        self._squares += delta * (score - self._mean)
        self.low = min(self.low, score)
        self.high = max(self.high, score)

    def result(self) -> dict[str, float | None]:
        if not self.count:
            return {"score_mean": None, "score_sd": None}
        return {
            "score_mean": self._mean,
            "score_sd": math.sqrt(self._squares / (self.count - 1))
            if self.count > 1
            else None,
            "score_min": self.low,
            "score_max": self.high,
        }


MEASUREMENTS: dict[str, Callable[[], Measurement]] = {
    "shares": Shares,
    "episodes": Episodes,
    "scores": ScoreSummary,
}


def measurement(name: str) -> Callable[[], Measurement]:
    """A built-in measurement by name, or ``package.module:factory``."""
    if name in MEASUREMENTS:
        return MEASUREMENTS[name]
    module, _, attribute = name.partition(":")
    if not attribute:
        raise ValueError(
            f"No measurement {name!r}: use one of {', '.join(MEASUREMENTS)} "
            "or package.module:factory"
        )
    return getattr(importlib.import_module(module), attribute)


class Probes:
    """Read-only reads of the design's state by path, after each result."""

    def __init__(self, replay: Replay, paths: Sequence[str]) -> None:
        self.service = replay.detector.primary_service
        self.paths = list(paths)
        for path in self.paths:
            self._read(path)

    def _targets(self) -> dict[str, Any]:
        targets: dict[str, Any] = {SERVICE: self.service}
        identifiers = getattr(self.service, "online_ids", [])
        pipelines = getattr(self.service, "pipelines", [])
        for identifier, graph in zip(identifiers, pipelines, strict=False):
            targets.setdefault(identifier, graph.model)
            for node in graph.nodes:
                transformer = getattr(node, "transformer", None)
                if transformer is not None:
                    targets.setdefault(node.id, transformer)
        return targets

    def _read(self, path: str) -> Any:
        head, *attributes = path.split(".")
        targets = self._targets()
        if head not in targets or not attributes:
            raise ValueError(
                f"No probe {path!r}: start with a step id or {SERVICE!r} and name "
                f"an attribute; this design has {', '.join(sorted(targets))}"
            )
        value = targets[head]
        for attribute in attributes:
            if attribute.startswith("__"):
                raise ValueError(f"No probe {path!r}: dunder attributes stay closed")
            value = getattr(value, attribute)
        return value

    def read(self) -> dict[str, Any]:
        return {path: _cell(self._read(path)) for path in self.paths}


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return number if math.isfinite(number) else None


def _seconds(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return datetime.fromisoformat(text).timestamp()


def read_points(
    rows: Iterable[Sequence[str]], columns: Sequence[str], topics: dict[str, str]
) -> Iterator[tuple[str, float, float]]:
    """Each bound value of a CSV body as (topic, seconds, value), in order.

    An empty cell is a gap; a row before its predecessor is refused.
    """
    last = -math.inf
    positions = [
        (index, topics[name]) for index, name in enumerate(columns) if name in topics
    ]
    for number, row in enumerate(rows, start=2):
        if not row:
            continue
        stamp = _seconds(row[0])
        if stamp < last:
            raise ValueError(f"Row {number} is earlier than the row before it")
        last = stamp
        for index, topic in positions:
            cell = row[index + 1].strip() if index + 1 < len(row) else ""
            if cell:
                yield topic, stamp, float(cell)


@dataclass
class LocalRun:
    """What a local replay did, beside the trace it wrote."""

    design_fingerprint: str
    engine: dict[str, str]
    points: int = 0
    results: int = 0
    alarms: int = 0
    stats: dict[str, int] = field(default_factory=dict)
    measurements: dict[str, float | None] = field(default_factory=dict)


def load_design(path: Path) -> PipelineDefinition:
    """A design file as the composer saves it, or a bare definition."""
    document = json.loads(path.read_text())
    return PipelineDefinition.model_validate(document.get("definition", document))


def replay_csv(
    definition: PipelineDefinition,
    data: TextIO,
    trace: TextIO | None = None,
    *,
    bindings: dict[str, str] | None = None,
    probes: Sequence[str] = (),
    measurements: Sequence[str] = ("shares", "episodes", "scores"),
    alignment: RunAlignment | None = None,
    memory_limit_mb: int = DEFAULT_MEMORY_MB,
) -> LocalRun:
    """Replay a design over a CSV body and write its trace, if asked.

    ``bindings`` maps input slot ids to column names. A slot left out takes
    the column named like it, or the only column for a one-slot design.
    """
    reader = csv.reader(data)
    header = next(reader)
    columns = [name.strip() for name in header[1:]]
    compiled = compile_pipeline(definition)
    chosen = _bound(compiled.definition, columns, bindings or {})
    execution = bind_dataset(
        compiled.definition,
        {
            slot: BoundSeries(
                id=name, position=columns.index(name), name=name, unit=None
            )
            for slot, name in chosen.items()
        },
        run_id="local",
    )
    topics = {chosen[item.slot_id]: item.accepted_topic for item in execution.bindings}
    replay = Replay(
        detection_config(execution, alignment or RunAlignment(), memory_limit_mb)
    )
    measures = {name: measurement(name)() for name in measurements}
    run = LocalRun(design_fingerprint=execution.fingerprint, engine=dict(ENGINE))
    try:
        reads = Probes(replay, probes)
        writer = None
        if trace is not None:
            writer = csv.DictWriter(trace, fieldnames=[*TRACE_COLUMNS, *probes])
            writer.writeheader()
        for topic, stamp, value in read_points(reader, columns, topics):
            run.points += 1
            result = replay.step(topic, stamp, value)
            if result is None:
                continue
            row = _row(result) | reads.read()
            for item in measures.values():
                item.update(row)
            if writer is not None:
                writer.writerow(row | {"timestamp": result.timestamp.isoformat()})
        run.results = replay.sequence
        run.alarms = replay.alarm_count
        run.stats = replay.stats()
        for name, item in measures.items():
            run.measurements.update(
                {f"{name}.{key}": value for key, value in item.result().items()}
            )
    finally:
        replay.close()
    return run


def _bound(
    definition: PipelineDefinition, columns: Sequence[str], bindings: dict[str, str]
) -> dict[str, str]:
    """Each input slot's column: as given, named like the slot, or the only one."""
    slots = [slot.id for slot in definition.input_slots]
    chosen = dict(bindings)
    for slot in slots:
        if slot in chosen:
            continue
        if slot in columns:
            chosen[slot] = slot
        elif len(slots) == 1 and len(columns) == 1:
            chosen[slot] = columns[0]
    missing = sorted(set(slots) - set(chosen))
    unknown = sorted(name for name in chosen.values() if name not in columns)
    if missing or unknown:
        raise ValueError(
            f"Bind every input to a column: missing {missing}, unknown {unknown}; "
            f"the file has {list(columns)}"
        )
    return chosen


def _row(result: ReplayResult) -> dict[str, Any]:
    return {column: getattr(result, column) for column in TRACE_COLUMNS}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m off_key_mqtt_radar.dojo.local",
        description="Replay a design over a CSV file without the stack.",
    )
    parser.add_argument("design", type=Path, help="A design file or definition.")
    parser.add_argument(
        "data", type=Path, help="CSV: time, then one column per series."
    )
    parser.add_argument("--trace", type=Path, help="Where to write the trace CSV.")
    parser.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="SLOT=COLUMN",
        help="Bind an input slot to a column.",
    )
    parser.add_argument(
        "--probe",
        action="append",
        default=[],
        metavar="PATH",
        help="Read state after each result: <step id>.<attribute> or "
        "service.<attribute>.",
    )
    parser.add_argument(
        "--measure",
        action="append",
        default=None,
        metavar="NAME",
        help=f"A measurement: {', '.join(MEASUREMENTS)} or package.module:factory. "
        "Without one, all built-in ones.",
    )
    parser.add_argument("--memory-mb", type=int, default=DEFAULT_MEMORY_MB)
    args = parser.parse_args(argv)
    # The trace records every alarm; a log line per alarm would only slow it.
    logging.disable(logging.WARNING)
    bindings = dict(item.split("=", 1) for item in args.bind)
    try:
        definition = load_design(args.design)
        with args.data.open(newline="") as data:
            if args.trace is None:
                run = _run(definition, data, None, bindings, args)
            else:
                with args.trace.open("w", newline="") as trace:
                    run = _run(definition, data, trace, bindings, args)
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    json.dump(asdict(run), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def _run(definition, data, trace, bindings, args) -> LocalRun:
    return replay_csv(
        definition,
        data,
        trace,
        bindings=bindings,
        probes=args.probe,
        measurements=args.measure or list(MEASUREMENTS),
        memory_limit_mb=args.memory_mb,
    )


if __name__ == "__main__":
    raise SystemExit(main())
