"""Experiments: designs over suites with settings varied, read as one table.

An experiment is a study per cell of designs × grid values × suites. Grid keys
name any setting of a design by path; the keys in ``repeat_over`` are repeats,
folded into a mean and spread, and the others make arms beside the designs.
Its table shows any number of a run's metrics by path, so a new metric needs
no new column: arms as rows, suites as columns, and every arm paired with the
baseline by suite, dataset and repeat under a Wilcoxon signed-rank test.

Nothing here knows what an experiment is about. A study that cannot be put
this way is a gap in the Dojo, not a special case.
"""

import copy
import csv
import io
import itertools
import json
import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from statistics import mean, stdev
from types import NoneType, UnionType
from typing import Any, Union, cast, get_args, get_origin
from uuid import uuid4

from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Agent,
    DojoDataset,
    DojoExperiment,
    DojoRun,
    DojoStudy,
    DojoSuite,
    User,
)
from off_key_core.models.dojo_runs import ENGINE_KEY
from off_key_core.schemas.dojo import (
    ArmComparison,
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
    StudyCreate,
    SuiteRef,
    TableCell,
)
from off_key_core.schemas.pipelines import PipelineDefinition
from pydantic import BaseModel
from pydantic import ValidationError as SchemaError
from sqlalchemy import select

from ...errors import ConflictError, NotFoundError, ValidationError
from .owners import made_by
from .runs import ACTIVE, DojoRuns, request_cancel
from .suites import DojoSuites, _require_made_by, wilcoxon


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


def export_csv(export: ExperimentExport) -> str:
    """The export as one row per run: what pins it down, then every metric."""
    pinned = [
        "arm",
        "design",
        "settings",
        "repeat",
        "suite_id",
        "study_id",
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


def _study_means(
    cells: Sequence[ExperimentCell],
    runs: Sequence[DojoRun],
    found: Mapping[str, RunMetrics | None],
    path: str,
) -> dict[tuple[str, str], list[float]]:
    """Each study's mean over its datasets, by its cell's arm and suite."""
    means: dict[tuple[str, str], list[float]] = defaultdict(list)
    for cell in cells:
        if cell.study_id is None:
            continue
        numbers = [
            value
            for run in runs
            if run.study_id == cell.study_id
            and (value := metric_value(found.get(run.id), path)) is not None
        ]
        if numbers:
            means[(cell.arm, cell.suite_id)].append(mean(numbers))
    return means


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


class DojoExperiments:
    def __init__(self, session):
        self.session = session
        self.suites = DojoSuites(session)

    async def create(
        self,
        request: ExperimentCreate,
        *,
        created_by: int | None,
        created_by_agent: Agent | None = None,
    ) -> ExperimentView:
        await require_application_writes(self.session)
        suites = [await self.suites._suite(item) for item in request.suite_ids]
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
        repeats = [
            dict(zip(request.repeat_over, values, strict=True))
            for values in itertools.product(
                *(request.grid[key] for key in request.repeat_over)
            )
        ]
        await DojoRuns(self.session).require_queue_room()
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
        bindings = {item.name: item.bindings for item in request.designs}
        cells = []
        for arm, definition in arms:
            for repeat in repeats:
                repeated = definition
                for key, value in repeat.items():
                    repeated = apply_setting(repeated, key, value)
                try:
                    design = PipelineDefinition.model_validate(repeated)
                except SchemaError as error:
                    raise ValidationError(
                        f"{arm.name}: {error.errors()[0]['msg']}"
                    ) from None
                for suite in suites:
                    study = await self.suites.queue_study(
                        StudyCreate(
                            suite_id=suite.id,
                            name=f"{request.name.strip()}: {arm.name}"[:120],
                            definition=design,
                            bindings=bindings[arm.design],
                            alignment=request.alignment,
                        ),
                        created_by=created_by,
                        created_by_agent=created_by_agent,
                        experiment_id=experiment.id,
                    )
                    cells.append(
                        ExperimentCell(
                            arm=arm.name,
                            suite_id=suite.id,
                            repeat=repeat,
                            study_id=study.id,
                        )
                    )
        experiment.config = {
            "arms": [arm.model_dump(mode="json") for arm, _ in arms],
            "suite_ids": request.suite_ids,
            "grid": request.grid,
            "repeat_over": request.repeat_over,
            "alignment": request.alignment.model_dump(mode="json"),
            "cells": [cell.model_dump(mode="json") for cell in cells],
            **({"created_by_agent": created_by_agent.name} if created_by_agent else {}),
        }
        await self.session.commit()
        return await self.get(experiment.id)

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
            suite_ids=config["suite_ids"],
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
        """One metric for every arm on every suite, and each arm against the
        baseline. Reading it calculates missing metrics for a few seconds."""
        _require_metric(query.metric)
        row = await self._experiment(experiment_id)
        arms = [item["name"] for item in row.config["arms"]]
        baseline = query.baseline or arms[0]
        if baseline not in arms:
            raise ValidationError(f"No arm {baseline!r}")
        cells = await self._cells(row)
        runs, found = await self._measured(cells, caller=caller)
        # Each run's value, by its cell's arm, suite and repeat.
        values: dict[tuple[str, str, str], dict[str, float | None]] = defaultdict(dict)
        pending: Counter[tuple[str, str]] = Counter()
        study_values: dict[tuple[str, str], list[float]] = defaultdict(list)
        for cell in cells:
            repeat = json.dumps(cell.repeat, sort_keys=True)
            mine = [run for run in runs if run.study_id == cell.study_id]
            numbers = []
            for run in mine:
                value = metric_value(found.get(run.id), query.metric)
                values[(cell.arm, cell.suite_id, repeat)][run.dataset_id] = value
                if found.get(run.id) is None:
                    pending[(cell.arm, cell.suite_id)] += 1
                if value is not None:
                    numbers.append(value)
            if cell.study_id is None:
                continue
            if numbers:
                study_values[(cell.arm, cell.suite_id)].append(mean(numbers))
        suite_ids = row.config["suite_ids"]
        table_cells = [
            TableCell(
                arm=arm,
                suite_id=suite_id,
                value=_spread(study_values[(arm, suite_id)]),
                pending=pending[(arm, suite_id)],
            )
            for arm in arms
            for suite_id in suite_ids
        ]
        overall = [
            TableCell(
                arm=arm,
                suite_id="",
                value=_spread(
                    [
                        value
                        for suite_id in suite_ids
                        for value in study_values[(arm, suite_id)]
                    ]
                ),
                pending=sum(pending[(arm, suite_id)] for suite_id in suite_ids),
            )
            for arm in arms
        ]
        comparisons = [
            self._compare(arm, baseline, values) for arm in arms if arm != baseline
        ]
        names = {suite.id: suite.name for suite in await self._suites(suite_ids)}
        return ExperimentTable(
            experiment_id=row.id,
            metric=query.metric,
            baseline=baseline,
            arms=arms,
            suites=[
                SuiteRef(id=item, name=names.get(item, item)) for item in suite_ids
            ],
            cells=table_cells,
            overall=overall,
            comparisons=comparisons,
            complete=not sum(pending.values()) and all(c.study_id for c in cells),
            metrics=METRICS,
        )

    async def front(
        self,
        experiment_id: str,
        query: ExperimentFrontQuery,
        caller: User | Agent | None = None,
    ) -> ExperimentFront:
        """The arms over several metrics at once: which keep every constraint,
        and in what order they leave the front. Values are over every suite."""
        objectives = query.objectives()
        constraints = query.constraints()
        for item in [*objectives, *constraints]:
            _require_metric(item.metric)
        row = await self._experiment(experiment_id)
        arms = [item["name"] for item in row.config["arms"]]
        cells = await self._cells(row)
        runs, found = await self._measured(cells, caller=caller)

        def spreads(path: str) -> dict[str, Spread]:
            means = _study_means(cells, runs, found, path)
            return {
                arm: _spread(
                    [
                        v
                        for (name, _), values in means.items()
                        if name == arm
                        for v in values
                    ]
                )
                for arm in arms
            }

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
            complete=not pending and all(cell.study_id for cell in cells),
            metrics=METRICS,
        )

    async def export(
        self, experiment_id: str, caller: User | Agent | None = None
    ) -> ExperimentExport:
        """Every run with all its numbers and what pins it down."""
        row = await self._experiment(experiment_id)
        cells = await self._cells(row)
        runs, found = await self._measured(cells, caller=caller)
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
        by_study = {cell.study_id: cell for cell in cells if cell.study_id}
        exported = []
        for run in runs:
            cell = by_study[run.study_id]
            arm = arms[cell.arm]
            dataset = datasets.get(run.dataset_id)
            metrics = found.get(run.id)
            exported.append(
                ExportedRun(
                    arm=cell.arm,
                    design=arm["design"],
                    settings=arm["settings"],
                    repeat=cell.repeat,
                    suite_id=cell.suite_id,
                    study_id=run.study_id,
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
                .join(DojoStudy, DojoStudy.id == DojoRun.study_id)
                .where(DojoStudy.experiment_id == row.id, DojoRun.status.in_(ACTIVE))
                .with_for_update(of=DojoRun)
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
        """Delete an experiment with its studies, once none of their runs waits."""
        await require_application_writes(self.session)
        row = await self._experiment(experiment_id)
        _require_made_by(caller, row.created_by_agent_id, "experiments")
        studies = (
            await self.session.scalars(
                select(DojoStudy.id).where(DojoStudy.experiment_id == row.id)
            )
        ).all()
        await self.suites._delete_studies(list(studies), caller)
        await self.session.delete(row)
        await self.session.commit()

    # Helpers

    @staticmethod
    def _compare(
        arm: str,
        baseline: str,
        values: Mapping[tuple[str, str, str], dict[str, float | None]],
    ) -> ArmComparison:
        deltas = []
        for (name, suite_id, repeat), by_dataset in values.items():
            if name != arm:
                continue
            reference = values.get((baseline, suite_id, repeat), {})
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
        cells: Sequence[ExperimentCell],
        caller: User | Agent | None = None,
    ):
        study_ids = [cell.study_id for cell in cells if cell.study_id]
        runs = await self.suites._runs(study_ids)
        labels = await self.suites._labels(
            list({run.dataset_id for run in runs}), caller=caller
        )
        found = await self.suites._metrics(runs, labels, calculate=True)
        return runs, found

    async def _cells(self, row: DojoExperiment) -> list[ExperimentCell]:
        """The cells, with deleted studies marked."""
        cells = [ExperimentCell.model_validate(item) for item in row.config["cells"]]
        known = set(
            (
                await self.session.scalars(
                    select(DojoStudy.id).where(DojoStudy.experiment_id == row.id)
                )
            ).all()
        )
        return [
            cell
            if cell.study_id in known
            else cell.model_copy(update={"study_id": None})
            for cell in cells
        ]

    async def _summary(self, row: DojoExperiment) -> ExperimentSummary:
        statuses = (
            await self.session.scalars(
                select(DojoRun.status)
                .join(DojoStudy, DojoStudy.id == DojoRun.study_id)
                .where(DojoStudy.experiment_id == row.id)
            )
        ).all()
        runs = Counter(statuses)
        config = row.config
        return ExperimentSummary(
            id=row.id,
            name=row.name,
            description=row.description,
            arms=len(config["arms"]),
            suites=len(config["suite_ids"]),
            studies=len(config["cells"]),
            runs=dict(runs),
            complete=bool(statuses) and not any(item in ACTIVE for item in statuses),
            created_by=row.created_by,
            created_by_agent=config.get("created_by_agent"),
            created_at=row.created_at,
        )

    async def _suites(self, suite_ids: Sequence[str]):
        return (
            await self.session.scalars(
                select(DojoSuite).where(DojoSuite.id.in_(suite_ids))
            )
        ).all()

    async def _experiment(self, experiment_id: str) -> DojoExperiment:
        row = await self.session.get(DojoExperiment, experiment_id)
        if row is None:
            raise NotFoundError("Experiment not found")
        return row
