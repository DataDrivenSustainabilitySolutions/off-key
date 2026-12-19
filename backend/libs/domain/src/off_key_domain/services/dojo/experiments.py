"""Experiments: designs over datasets with settings varied, read as one table.

An experiment is a run per cell of designs × grid values × datasets. Grid keys
name any setting of a design by path; the keys in ``repeat_over`` are repeats,
folded into a mean and spread, and the others make arms beside the designs.
Its table shows any number of a run's metrics by path, so a new metric needs
no new column: arms as rows, datasets as columns, and every arm paired with the
baseline by dataset and repeat under a Wilcoxon signed-rank test.

Nothing here knows what an experiment is about. A comparison that cannot be put
this way is a gap in the Dojo, not a special case.
"""

import copy
import csv
import io
import itertools
import json
import math
import time
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from statistics import mean, stdev
from types import NoneType, UnionType
from typing import Any, Union, cast, get_args, get_origin
from uuid import uuid4

from off_key_core.config.logs import log_security_event
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Agent,
    DojoDataset,
    DojoExperiment,
    DojoLabel,
    DojoRun,
    DojoRunResult,
    DojoSeries,
    User,
)
from off_key_core.models.dojo_runs import ENGINE_KEY
from off_key_core.schemas.dojo import (
    ArmComparison,
    DatasetRef,
    ExperimentArm,
    ExperimentCell,
    ExperimentCreate,
    ExperimentExport,
    ExperimentFront,
    ExperimentFrontQuery,
    ExperimentListPage,
    ExperimentListQuery,
    ExperimentSummary,
    ExperimentTable,
    ExperimentTableQuery,
    ExperimentView,
    ExportedRun,
    FrontPoint,
    RunMetrics,
    RunStatus,
    Spread,
    TableCell,
)
from off_key_core.schemas.pipelines import PipelineDefinition
from pydantic import BaseModel
from pydantic import ValidationError as SchemaError
from sqlalchemy import delete, select, update

from ...errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from .labels import dataset_series, labels_hidden
from .metrics import DojoMetrics
from .owners import evidence_runs, made_by
from .runs import ACTIVE, DojoRuns, compile_design, request_cancel

# Reading an experiment calculates missing metrics for at most this long;
# the rest wait for the next read.
CALCULATE_SECONDS = 8.0


def metric_paths(model: type[BaseModel] = RunMetrics, prefix: str = "") -> list[str]:
    """Every number of a run's metrics, by its dotted path."""
    found = []
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if get_origin(annotation) in (Union, UnionType):
            options = [item for item in get_args(annotation) if item is not NoneType]
            annotation = options[0] if len(options) == 1 else None
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            found.extend(metric_paths(annotation, f"{prefix}{name}."))
        elif annotation in (int, float, bool):
            found.append(f"{prefix}{name}")
    return found


METRICS = metric_paths()


def metric_value(metrics: RunMetrics | None, path: str) -> float | None:
    value: Any = metrics
    for name in path.split("."):
        if value is None:
            return None
        value = getattr(value, name)
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def apply_setting(definition: dict, path: str, value: Any) -> dict:
    """A copy of a design with one setting changed, by its path."""
    changed = copy.deepcopy(definition)
    parts = path.split(".")
    if parts[0] == "settings":
        changed.setdefault("settings", {})[parts[1]] = value
        return changed
    node_id, setting = parts[1], parts[3]
    for node in changed.get("nodes", []):
        if node.get("id") == node_id:
            node.setdefault("params", {})[setting] = value
            return changed
    raise ValidationError(f"The design has no step {node_id!r} for {path!r}")


def _label(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def _shown(value: Any) -> str:
    if isinstance(value, dict):
        rest = ", ".join(
            f"{key} {_shown(item)}" for key, item in value.items() if key != "kind"
        )
        kind = value.get("kind")
        if kind is None:
            return rest
        return f"{kind} ({rest})" if rest else str(kind)
    if isinstance(value, list):
        return "[" + ", ".join(_shown(item) for item in value) + "]"
    return value if isinstance(value, str) else json.dumps(value)


def arm_name(design: str, settings: dict[str, Any]) -> str:
    """A design's name and its grid values as a reader says them: each
    setting by its last name unless two share it, a choice by its kind."""
    last = [key.rsplit(".", 1)[-1] for key in settings]
    return " · ".join(
        [
            design,
            *(
                f"{short if last.count(short) == 1 else key}={_shown(value)}"
                for (key, value), short in zip(settings.items(), last, strict=True)
            ),
        ]
    )


def _spread(values: Sequence[float]) -> Spread:
    return Spread(
        mean=mean(values) if values else None,
        sd=stdev(values) if len(values) > 1 else None,
        repeats=len(values),
    )


def wilcoxon(deltas: Sequence[float]) -> float | None:
    """Two-sided p-value of the Wilcoxon signed-rank test, zeros dropped.

    Exact from the distribution of rank sums when no two differences tie,
    otherwise the normal approximation with the tie correction.
    """
    values = [item for item in deltas if item != 0]
    n = len(values)
    if n < 2:
        return None
    order = sorted(range(n), key=lambda index: abs(values[index]))
    ranks = [0.0] * n
    groups = []
    start = 0
    for end in range(1, n + 1):
        if end == n or abs(values[order[end]]) != abs(values[order[start]]):
            rank = (start + end + 1) / 2
            for index in order[start:end]:
                ranks[index] = rank
            groups.append(end - start)
            start = end
    positive = sum(rank for rank, value in zip(ranks, values, strict=True) if value > 0)
    total = n * (n + 1) / 2
    statistic = min(positive, total - positive)
    if all(size == 1 for size in groups):
        # Ways each rank sum arises when every sign is a coin toss.
        counts = [1] + [0] * int(total)
        for rank in range(1, n + 1):
            for value in range(int(total), rank - 1, -1):
                counts[value] += counts[value - rank]
        tail = sum(counts[: int(statistic) + 1]) / 2**n
        return min(1.0, 2 * tail)
    expected = total / 2
    variance = (
        n * (n + 1) * (2 * n + 1) / 24 - sum(size**3 - size for size in groups) / 48
    )
    if variance <= 0:
        return None
    z = (statistic - expected) / math.sqrt(variance)
    return min(1.0, math.erfc(abs(z) / math.sqrt(2)))


def _bind(
    slots, series: list[DojoSeries], bindings: dict[str, str]
) -> tuple[dict[str, DojoSeries], str]:
    """Each slot's series in one dataset, and the slots none fits."""
    by_name = {item.name: item for item in series}
    chosen: dict[str, DojoSeries] = {}
    missing = []
    for slot in slots:
        name = bindings.get(slot.id)
        if name is not None:
            item = by_name.get(name)
        elif len(slots) == 1 and len(series) == 1:
            item = series[0]
        else:
            item = by_name.get(slot.id) or by_name.get(slot.label)
        if item is None:
            missing.append(repr(slot.id))
        else:
            chosen[slot.id] = item
    return chosen, ", ".join(missing)


def _require_made_by(
    caller: User | Agent | None, agent_id: int | None, what: str
) -> None:
    if isinstance(caller, Agent) and agent_id != caller.id:
        raise ForbiddenError(f"A key changes and deletes only the {what} it made")


def export_csv(export: ExperimentExport) -> str:
    """The export as one row per run: what pins it down, then every metric."""
    pinned = [
        "arm",
        "design",
        "settings",
        "repeat",
        "run_id",
        "dataset_id",
        "dataset_name",
        "dataset_points",
        "design_fingerprint",
        "engine",
        "status",
    ]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([*pinned, *METRICS])
    for run in export.runs:
        row = run.model_dump(mode="json")
        writer.writerow(
            [
                *(
                    _label(row[name]) if isinstance(row[name], dict) else row[name]
                    for name in pinned
                ),
                *(
                    "" if run.metrics[path] is None else run.metrics[path]
                    for path in METRICS
                ),
            ]
        )
    return out.getvalue()


def _require_metric(path: str) -> None:
    if path not in METRICS:
        raise ValidationError(f"No metric {path!r}; choose one of {', '.join(METRICS)}")


def _arm_values(
    cells: Sequence[ExperimentCell],
    found: Mapping[str, RunMetrics | None],
    path: str,
) -> dict[str, list[float]]:
    """Each arm's metric values across all datasets and repeats."""
    values: dict[str, list[float]] = defaultdict(list)
    for cell in cells:
        if cell.run_id is None:
            continue
        value = metric_value(found.get(cell.run_id), path)
        if value is not None:
            values[cell.arm].append(value)
    return values


def _dominates(left: Sequence[float], right: Sequence[float]) -> bool:
    """Whether ``left`` is at least as good everywhere and better somewhere,
    where higher is better."""
    return all(a >= b for a, b in zip(left, right, strict=True)) and any(
        a > b for a, b in zip(left, right, strict=True)
    )


def _ranks(points: Mapping[str, Sequence[float]]) -> dict[str, int]:
    """Non-dominated sorting: rank 1 is the front, rank 2 the front of the rest."""
    left = dict(points)
    ranks: dict[str, int] = {}
    rank = 1
    while left:
        layer = [
            name
            for name, values in left.items()
            if not any(_dominates(other, values) for other in left.values())
        ]
        for name in layer:
            ranks[name] = rank
            del left[name]
        rank += 1
    return ranks


def _build_arms(request: ExperimentCreate) -> list[tuple[ExperimentArm, dict]]:
    arm_keys = [key for key in request.grid if key not in request.repeat_over]
    arms: list[tuple[ExperimentArm, dict]] = []
    for design in request.designs:
        base = design.definition.model_dump(mode="json")
        for values in itertools.product(*(request.grid[key] for key in arm_keys)):
            settings = dict(zip(arm_keys, values, strict=True))
            definition = base
            for key, value in settings.items():
                definition = apply_setting(definition, key, value)
            name = arm_name(design.name, settings)
            arms.append(
                (
                    ExperimentArm(name=name, design=design.name, settings=settings),
                    definition,
                )
            )
    return arms


def _resolve_bindings(
    slots,
    datasets: Sequence[DojoDataset],
    series_by_dataset: Mapping[str, list[DojoSeries]],
    bindings: dict[str, str],
) -> list[tuple[DojoDataset, dict[str, DojoSeries]]]:
    unknown = sorted(set(bindings) - {slot.id for slot in slots})
    if unknown:
        raise ValidationError(
            f"The design has no input {', '.join(map(repr, unknown))}"
        )
    bound: list[tuple[DojoDataset, dict[str, DojoSeries]]] = []
    problems = []
    for dataset in datasets:
        chosen, missing = _bind(slots, series_by_dataset[dataset.id], bindings)
        if missing:
            problems.append(f"{dataset.name!r} has no series for {missing}")
        bound.append((dataset, chosen))
    if problems:
        raise ValidationError(
            "Name a series for each input in `bindings`: "
            + "; ".join(problems[:5])
            + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
        )
    return bound


class DojoExperiments:
    def __init__(self, session):
        self.session = session

    async def create(
        self,
        request: ExperimentCreate,
        *,
        created_by: int | None,
        created_by_agent: Agent | None = None,
    ) -> ExperimentView:
        await require_application_writes(self.session)
        datasets = await self._require_datasets(request.dataset_ids)
        series_by_dataset = {
            dataset.id: await dataset_series(self.session, dataset.id)
            for dataset in datasets
        }
        arms = _build_arms(request)
        repeats = [
            dict(zip(request.repeat_over, values, strict=True))
            for values in itertools.product(
                *(request.grid[key] for key in request.repeat_over)
            )
        ]
        runs_service = DojoRuns(self.session)
        await runs_service.require_queue_room()
        experiment = DojoExperiment(
            id=str(uuid4()),
            name=request.name.strip(),
            description=request.description,
            config={},
            created_by=created_by,
            created_by_agent_id=created_by_agent.id if created_by_agent else None,
        )
        self.session.add(experiment)
        await self.session.flush()
        bindings_by_design = {item.name: item.bindings for item in request.designs}
        cells = self._queue_cells(
            runs_service,
            experiment,
            request,
            arms,
            repeats,
            datasets,
            series_by_dataset,
            bindings_by_design,
            created_by=created_by,
            created_by_agent=created_by_agent,
        )
        experiment.config = {
            "arms": [arm.model_dump(mode="json") for arm, _ in arms],
            "dataset_ids": request.dataset_ids,
            "grid": request.grid,
            "repeat_over": request.repeat_over,
            "alignment": request.alignment.model_dump(mode="json"),
            "cells": [cell.model_dump(mode="json") for cell in cells],
            **({"created_by_agent": created_by_agent.name} if created_by_agent else {}),
        }
        await self.session.commit()
        return await self.get(experiment.id)

    def _queue_cells(
        self,
        runs_service: DojoRuns,
        experiment: DojoExperiment,
        request: ExperimentCreate,
        arms: Sequence[tuple[ExperimentArm, dict]],
        repeats: Sequence[dict[str, Any]],
        datasets: Sequence[DojoDataset],
        series_by_dataset: Mapping[str, list[DojoSeries]],
        bindings_by_design: Mapping[str, dict[str, str]],
        *,
        created_by: int | None,
        created_by_agent: Agent | None,
    ) -> list[ExperimentCell]:
        cells: list[ExperimentCell] = []
        for arm, definition in arms:
            for repeat in repeats:
                compiled = self._compile_repeat(arm.name, definition, repeat)
                bound = _resolve_bindings(
                    compiled.definition.input_slots,
                    datasets,
                    series_by_dataset,
                    bindings_by_design[arm.design],
                )
                run_name = f"{experiment.name}: {arm.name}"[:120]
                for dataset, chosen in bound:
                    run_id = runs_service.queue(
                        dataset,
                        compiled,
                        chosen,
                        name=run_name,
                        alignment=request.alignment,
                        created_by=created_by,
                        created_by_agent=created_by_agent,
                        experiment_id=experiment.id,
                    )
                    cells.append(
                        ExperimentCell(
                            arm=arm.name,
                            dataset_id=dataset.id,
                            repeat=repeat,
                            run_id=run_id,
                        )
                    )
        return cells

    @staticmethod
    def _compile_repeat(arm_label: str, definition: dict, repeat: dict[str, Any]):
        repeated = definition
        for key, value in repeat.items():
            repeated = apply_setting(repeated, key, value)
        try:
            design = PipelineDefinition.model_validate(repeated)
        except SchemaError as error:
            raise ValidationError(f"{arm_label}: {error.errors()[0]['msg']}") from None
        return compile_design(design)

    async def list_experiments(
        self, query: ExperimentListQuery, caller: User | Agent | None = None
    ) -> ExperimentListPage:
        statement = select(DojoExperiment)
        if query.mine and caller is not None:
            statement = statement.where(
                made_by(
                    caller,
                    DojoExperiment.created_by,
                    DojoExperiment.created_by_agent_id,
                )
            )
        rows = (
            await self.session.scalars(
                statement.order_by(DojoExperiment.created_at.desc(), DojoExperiment.id)
                .offset(query.offset)
                .limit(query.limit + 1)
            )
        ).all()
        page = rows[: query.limit]
        return ExperimentListPage(
            items=[await self._summary(row) for row in page],
            next_offset=query.offset + query.limit if len(rows) > query.limit else None,
        )

    async def get(self, experiment_id: str) -> ExperimentView:
        row = await self._experiment(experiment_id)
        config = row.config
        return ExperimentView(
            **(await self._summary(row)).model_dump(),
            arm_list=[ExperimentArm.model_validate(item) for item in config["arms"]],
            dataset_ids=config["dataset_ids"],
            grid=config["grid"],
            repeat_over=config["repeat_over"],
            cells=await self._cells(row),
        )

    async def table(
        self,
        experiment_id: str,
        query: ExperimentTableQuery,
        caller: User | Agent | None = None,
    ) -> ExperimentTable:
        """One metric for every arm on every dataset, and each arm against the
        baseline. Reading it calculates missing metrics for a few seconds."""
        _require_metric(query.metric)
        row = await self._experiment(experiment_id)
        arms = [item["name"] for item in row.config["arms"]]
        baseline = query.baseline or arms[0]
        if baseline not in arms:
            raise ValidationError(f"No arm {baseline!r}")
        cells = await self._cells(row)
        _, found = await self._measured(row.id, caller=caller)
        # Each run's value, by (arm, repeat) -> dataset_id -> value.
        values: dict[tuple[str, str], dict[str, float | None]] = defaultdict(dict)
        pending: Counter[tuple[str, str]] = Counter()
        cell_values: dict[tuple[str, str], list[float]] = defaultdict(list)
        for cell in cells:
            repeat = json.dumps(cell.repeat, sort_keys=True)
            if cell.run_id is None:
                continue
            metrics = found.get(cell.run_id)
            value = metric_value(metrics, query.metric)
            values[(cell.arm, repeat)][cell.dataset_id] = value
            if metrics is None:
                pending[(cell.arm, cell.dataset_id)] += 1
            if value is not None:
                cell_values[(cell.arm, cell.dataset_id)].append(value)
        dataset_ids = row.config["dataset_ids"]
        table_cells = [
            TableCell(
                arm=arm,
                dataset_id=dataset_id,
                value=_spread(cell_values[(arm, dataset_id)]),
                pending=pending[(arm, dataset_id)],
            )
            for arm in arms
            for dataset_id in dataset_ids
        ]
        overall = [
            TableCell(
                arm=arm,
                dataset_id="",
                value=_spread(
                    [
                        value
                        for dataset_id in dataset_ids
                        for value in cell_values[(arm, dataset_id)]
                    ]
                ),
                pending=sum(pending[(arm, dataset_id)] for dataset_id in dataset_ids),
            )
            for arm in arms
        ]
        comparisons = [
            self._compare(arm, baseline, values) for arm in arms if arm != baseline
        ]
        names = await self._dataset_names(dataset_ids)
        return ExperimentTable(
            experiment_id=row.id,
            metric=query.metric,
            baseline=baseline,
            arms=arms,
            datasets=[
                DatasetRef(id=item, name=names.get(item, item)) for item in dataset_ids
            ],
            cells=table_cells,
            overall=overall,
            comparisons=comparisons,
            complete=not sum(pending.values()) and all(c.run_id for c in cells),
            metrics=METRICS,
        )

    async def front(
        self,
        experiment_id: str,
        query: ExperimentFrontQuery,
        caller: User | Agent | None = None,
    ) -> ExperimentFront:
        """The arms over several metrics at once: which keep every constraint,
        and in what order they leave the front. Values are over every dataset."""
        objectives = query.objectives()
        constraints = query.constraints()
        for item in [*objectives, *constraints]:
            _require_metric(item.metric)
        row = await self._experiment(experiment_id)
        arms = [item["name"] for item in row.config["arms"]]
        cells = await self._cells(row)
        runs, found = await self._measured(row.id, caller=caller)

        def spreads(path: str) -> dict[str, Spread]:
            by_arm = _arm_values(cells, found, path)
            return {arm: _spread(by_arm[arm]) for arm in arms}

        by_objective = [spreads(item.metric) for item in objectives]
        by_constraint = [spreads(item.metric) for item in constraints]
        points = {}
        for arm in arms:
            values = [item[arm] for item in by_objective]
            limits = [item[arm] for item in by_constraint]
            violations = [
                str(constraint)
                for constraint, value in zip(constraints, limits, strict=True)
                if not constraint.holds(value.mean)
            ]
            points[arm] = (values, limits, violations)
        signs = [1.0 if item.direction == "max" else -1.0 for item in objectives]
        ranked = {}
        for arm, (values, _, violations) in points.items():
            means = [value.mean for value in values]
            if not violations and all(item is not None for item in means):
                ranked[arm] = [
                    sign * cast(float, item)
                    for sign, item in zip(signs, means, strict=True)
                ]
        ranks = _ranks(ranked)
        pending = sum(1 for run in runs if found.get(run.id) is None)
        return ExperimentFront(
            experiment_id=row.id,
            objectives=objectives,
            constraints=constraints,
            points=[
                FrontPoint(
                    arm=arm,
                    values=values,
                    constraint_values=limits,
                    feasible=not violations,
                    violations=violations,
                    rank=ranks.get(arm),
                    dominated_by=[
                        other
                        for other in ranked
                        if arm in ranked and _dominates(ranked[other], ranked[arm])
                    ],
                )
                for arm, (values, limits, violations) in points.items()
            ],
            front=[arm for arm in arms if ranks.get(arm) == 1],
            complete=not pending and all(cell.run_id for cell in cells),
            metrics=METRICS,
        )

    async def export(
        self, experiment_id: str, caller: User | Agent | None = None
    ) -> ExperimentExport:
        """Every run with all its numbers and what pins it down."""
        row = await self._experiment(experiment_id)
        cells = await self._cells(row)
        runs, found = await self._measured(row.id, caller=caller)
        arms = {item["name"]: item for item in row.config["arms"]}
        datasets = {
            item.id: item
            for item in (
                await self.session.scalars(
                    select(DojoDataset).where(
                        DojoDataset.id.in_({run.dataset_id for run in runs})
                    )
                )
            ).all()
        }
        by_run = {run.id: run for run in runs}
        exported = []
        for cell in cells:
            if cell.run_id is None or cell.run_id not in by_run:
                continue
            run = by_run[cell.run_id]
            arm = arms[cell.arm]
            dataset = datasets.get(run.dataset_id)
            metrics = found.get(run.id)
            exported.append(
                ExportedRun(
                    arm=cell.arm,
                    design=arm["design"],
                    settings=arm["settings"],
                    repeat=cell.repeat,
                    run_id=run.id,
                    dataset_id=run.dataset_id,
                    dataset_name=dataset.name if dataset else run.dataset_id,
                    dataset_points=dataset.point_count if dataset else 0,
                    design_fingerprint=run.config["execution"]["fingerprint"],
                    engine=run.config.get(ENGINE_KEY, {}),
                    status=cast(RunStatus, run.status),
                    metrics={path: metric_value(metrics, path) for path in METRICS},
                )
            )
        return ExperimentExport(
            experiment_id=row.id,
            name=row.name,
            exported_at=datetime.now(UTC),
            grid=row.config["grid"],
            repeat_over=row.config["repeat_over"],
            runs=exported,
        )

    async def cancel(
        self, experiment_id: str, caller: User | Agent | None = None
    ) -> ExperimentView:
        await require_application_writes(self.session)
        row = await self._experiment(experiment_id)
        _require_made_by(caller, row.created_by_agent_id, "experiments")
        runs = (
            await self.session.scalars(
                select(DojoRun)
                .where(DojoRun.experiment_id == row.id, DojoRun.status.in_(ACTIVE))
                .with_for_update()
            )
        ).all()
        if not runs:
            raise ConflictError("No run of the experiment waits or runs")
        now = datetime.now(UTC)
        for run in runs:
            request_cancel(run, now)
        await self.session.commit()
        return await self.get(row.id)

    async def remove(
        self, experiment_id: str, caller: User | Agent | None = None
    ) -> None:
        """Delete an experiment with its runs, keeping evidence runs."""
        await require_application_writes(self.session)
        row = await self._experiment(experiment_id)
        _require_made_by(caller, row.created_by_agent_id, "experiments")
        runs = (
            await self.session.scalars(
                select(DojoRun).where(DojoRun.experiment_id == row.id).with_for_update()
            )
        ).all()
        if any(run.status in ACTIVE for run in runs):
            raise ConflictError("Cancel the experiment before deleting it")
        kept = await evidence_runs(self.session, [run.id for run in runs])
        run_ids = [run.id for run in runs if run.id not in kept]
        if kept:
            await self.session.execute(
                update(DojoRun).where(DojoRun.id.in_(kept)).values(experiment_id=None)
            )
        if run_ids:
            # Results carry no foreign key (see DojoRunResult).
            await self.session.execute(
                delete(DojoRunResult).where(DojoRunResult.run_id.in_(run_ids))
            )
            await self.session.execute(delete(DojoRun).where(DojoRun.id.in_(run_ids)))
        await self.session.delete(row)
        await self.session.commit()
        if isinstance(caller, Agent):
            log_security_event(
                "dojo_experiment_deleted_by_agent",
                caller.name,
                {"experiment_id": experiment_id, "runs": len(run_ids)},
            )

    # Helpers

    @staticmethod
    def _compare(
        arm: str,
        baseline: str,
        values: Mapping[tuple[str, str], dict[str, float | None]],
    ) -> ArmComparison:
        deltas = []
        for (name, repeat), by_dataset in values.items():
            if name != arm:
                continue
            reference = values.get((baseline, repeat), {})
            for dataset_id, value in by_dataset.items():
                other = reference.get(dataset_id)
                if value is not None and other is not None:
                    deltas.append(value - other)
        return ArmComparison(
            arm=arm,
            compared=len(deltas),
            higher=sum(1 for item in deltas if item > 0),
            lower=sum(1 for item in deltas if item < 0),
            ties=sum(1 for item in deltas if item == 0),
            mean_delta=mean(deltas) if deltas else None,
            p_value=wilcoxon(deltas),
        )

    async def _measured(
        self,
        experiment_id: str,
        caller: User | Agent | None = None,
    ) -> tuple[list[DojoRun], dict[str, RunMetrics | None]]:
        runs = list(
            (
                await self.session.scalars(
                    select(DojoRun)
                    .where(DojoRun.experiment_id == experiment_id)
                    .order_by(DojoRun.created_at, DojoRun.id)
                )
            ).all()
        )
        labels = await self._labels(
            list({run.dataset_id for run in runs}), caller=caller
        )
        metrics = DojoMetrics(self.session)
        found = {
            run.id: metrics.cached(run, labels.get(run.dataset_id, [])) for run in runs
        }
        started = time.monotonic()
        for run in runs:
            if run.status != "succeeded" or found[run.id] is not None:
                continue
            if time.monotonic() - started > CALCULATE_SECONDS:
                break
            found[run.id] = await metrics.calculate(run, labels.get(run.dataset_id, []))
            if found[run.id] is None:
                break
        return runs, found

    async def _labels(
        self,
        dataset_ids: Sequence[str],
        caller: User | Agent | None = None,
    ) -> dict[str, list[DojoLabel]]:
        found: dict[str, list[DojoLabel]] = defaultdict(list)
        if not dataset_ids:
            return found
        visible = list(dataset_ids)
        if isinstance(caller, Agent):
            rows = (
                await self.session.scalars(
                    select(DojoDataset).where(DojoDataset.id.in_(visible))
                )
            ).all()
            visible = [row.id for row in rows if not labels_hidden(row, caller)]
            if not visible:
                return found
        for label in (
            await self.session.scalars(
                select(DojoLabel)
                .where(DojoLabel.dataset_id.in_(visible))
                .order_by(DojoLabel.start_at, DojoLabel.id)
            )
        ).all():
            found[label.dataset_id].append(label)
        return found

    async def _cells(self, row: DojoExperiment) -> list[ExperimentCell]:
        """The cells, with deleted runs marked."""
        cells = [ExperimentCell.model_validate(item) for item in row.config["cells"]]
        known = set(
            (
                await self.session.scalars(
                    select(DojoRun.id).where(DojoRun.experiment_id == row.id)
                )
            ).all()
        )
        return [
            cell if cell.run_id in known else cell.model_copy(update={"run_id": None})
            for cell in cells
        ]

    async def _summary(self, row: DojoExperiment) -> ExperimentSummary:
        statuses = (
            await self.session.scalars(
                select(DojoRun.status).where(DojoRun.experiment_id == row.id)
            )
        ).all()
        runs = Counter(statuses)
        config = row.config
        return ExperimentSummary(
            id=row.id,
            name=row.name,
            description=row.description,
            arms=len(config["arms"]),
            datasets=len(config["dataset_ids"]),
            runs=dict(runs),
            complete=bool(statuses) and not any(item in ACTIVE for item in statuses),
            created_by=row.created_by,
            created_by_agent=config.get("created_by_agent"),
            created_at=row.created_at,
        )

    async def _require_datasets(self, dataset_ids: Sequence[str]) -> list[DojoDataset]:
        rows = {
            row.id: row
            for row in (
                await self.session.scalars(
                    select(DojoDataset).where(DojoDataset.id.in_(dataset_ids))
                )
            ).all()
        }
        missing = [item for item in dataset_ids if item not in rows]
        if missing:
            raise NotFoundError(f"No dataset {', '.join(map(repr, missing[:5]))}")
        return [rows[item] for item in dataset_ids]

    async def _dataset_names(self, dataset_ids: Sequence[str]) -> dict[str, str]:
        if not dataset_ids:
            return {}
        return dict(
            (
                await self.session.execute(
                    select(DojoDataset.id, DojoDataset.name).where(
                        DojoDataset.id.in_(dataset_ids)
                    )
                )
            ).all()
        )

    async def _experiment(self, experiment_id: str) -> DojoExperiment:
        row = await self.session.get(DojoExperiment, experiment_id)
        if row is None:
            raise NotFoundError("Experiment not found")
        return row
