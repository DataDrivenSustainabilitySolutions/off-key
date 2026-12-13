"""Queue, read, cancel and delete Dojo runs.

TACTIC compiles and binds the design when a run is created, so a run that is
accepted can only fail on what the data does to the model. The Dojo worker
on the RADAR image claims queued runs and executes them.
"""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

from off_key_core.config.logs import log_security_event
from off_key_core.db.locks import DOJO_QUEUE_LOCK
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Agent,
    DojoDataset,
    DojoPoint,
    DojoRun,
    DojoRunResult,
    DojoSeries,
    DojoStudy,
    User,
)
from off_key_core.models.dojo_runs import (
    STEP_SAMPLES_KEY,
    BoundSeries,
    bind_dataset,
    calibration_comparison,
    result_kind,
)
from off_key_core.models.pipelines import compile_pipeline
from off_key_core.schemas.dojo import (
    MAX_ACTIVE_RUNS,
    OutlineBucket,
    PromotedBinding,
    RunAlignment,
    RunBinding,
    RunCreate,
    RunListPage,
    RunListQuery,
    RunOutline,
    RunOutlineQuery,
    RunPromote,
    RunPromotion,
    RunResult,
    RunResultsPage,
    RunResultsQuery,
    RunStatus,
    RunSteps,
    RunSummary,
    RunView,
)
from off_key_core.schemas.pipelines import PipelineCreate, PipelineDefinition
from off_key_core.utils.json_budget import bounded_utf8_text
from sqlalchemy import Integer, delete, func, literal, select, text

from ...errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from ..pipelines.library import PipelineLibrary
from .labels import dataset_series
from .owners import made_by, require_no_evidence

ACTIVE = ("queued", "running")


class DojoRuns:
    def __init__(self, session):
        self.session = session

    async def create(
        self,
        request: RunCreate,
        *,
        created_by: int | None,
        created_by_agent: Agent | None = None,
    ) -> RunView:
        await require_application_writes(self.session)
        dataset = await self.session.get(DojoDataset, request.dataset_id)
        if dataset is None:
            raise NotFoundError("Dataset not found")
        compiled = compile_design(request.definition)
        comparison = None
        if request.compare_calibration:
            comparison = calibration_comparison(compiled)
            if comparison is None:
                raise ValidationError(
                    "Calibration methods are compared on a boundary over the "
                    "detector scores. This design alarms on a conformal "
                    "martingale, which has none; give it a detector that learns "
                    "continuously or a calibration method that adapts"
                )
        series = {
            item.id: item for item in await dataset_series(self.session, dataset.id)
        }
        unknown = sorted(set(request.bindings.values()) - series.keys())
        if unknown:
            raise ValidationError(
                f"The dataset has no series {', '.join(map(repr, unknown))}"
            )
        if request.alignment.replay_order == "delivery":
            bound_ids = sorted(set(request.bindings.values()))
            missing_seq = await self.session.scalar(
                select(DojoPoint.series_id)
                .where(
                    DojoPoint.series_id.in_(bound_ids),
                    DojoPoint.log_seq.is_(None),
                )
                .limit(1)
            )
            has_any_seq = await self.session.scalar(
                select(DojoPoint.series_id)
                .where(
                    DojoPoint.series_id.in_(bound_ids),
                    DojoPoint.log_seq.is_not(None),
                )
                .limit(1)
            )
            if missing_seq is not None or has_any_seq is None:
                raise ValidationError(
                    "Delivery-order replay requires a dataset copied from recorded "
                    "history with committed log sequence numbers"
                )
        await self.require_queue_room()
        run_id = self.queue(
            dataset,
            compiled,
            {slot: series[series_id] for slot, series_id in request.bindings.items()},
            name=request.name,
            alignment=request.alignment,
            comparison=comparison,
            created_by=created_by,
            created_by_agent=created_by_agent,
        )
        await self.session.commit()
        return await self.get(run_id)

    async def require_queue_room(self) -> None:
        """Hold the queue lock and refuse when it is full.

        A study's runs take one place together, and so do an experiment's, so
        neither can fill the queue; the worker claims single runs before a
        study's, so a long study never holds up a quick test.
        """
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": DOJO_QUEUE_LOCK}
        )
        place = func.coalesce(DojoStudy.experiment_id, DojoRun.study_id, DojoRun.id)
        active = await self.session.scalar(
            select(func.count(func.distinct(place)))
            .select_from(DojoRun)
            .outerjoin(DojoStudy, DojoStudy.id == DojoRun.study_id)
            .where(DojoRun.status.in_(ACTIVE))
        )
        if active >= MAX_ACTIVE_RUNS:
            raise ConflictError(
                f"At most {MAX_ACTIVE_RUNS} runs or studies can wait or run at "
                "once; wait for one to finish or cancel one"
            )

    def queue(
        self,
        dataset: DojoDataset,
        compiled,
        bound_series: dict[str, DojoSeries],
        *,
        name: str,
        alignment: RunAlignment,
        comparison=None,
        created_by: int | None,
        created_by_agent: Agent | None,
        study_id: str | None = None,
    ) -> str:
        """Bind the compiled design to the dataset's series and add a queued run."""
        run_id = str(uuid4())
        try:
            execution = bind_dataset(
                compiled.definition,
                {
                    slot: BoundSeries(
                        id=item.id,
                        position=item.position,
                        name=item.name,
                        unit=item.unit,
                    )
                    for slot, item in bound_series.items()
                },
                run_id=run_id,
            )
        except ValueError as exc:
            raise ValidationError(bounded_utf8_text(str(exc), 4096)) from exc
        bound = [bound_series[item.slot_id] for item in execution.bindings]
        self.session.add(
            DojoRun(
                id=run_id,
                dataset_id=dataset.id,
                study_id=study_id,
                name=name.strip(),
                status="queued",
                config={
                    "execution": execution.model_dump(mode="json"),
                    "alignment": alignment.model_dump(mode="json"),
                    "series": [
                        {
                            "id": item.id,
                            "topic": binding.accepted_topic,
                            "slot_id": binding.slot_id,
                            "name": item.name,
                        }
                        for item, binding in zip(bound, execution.bindings, strict=True)
                    ],
                    **({"calibration_comparison": comparison} if comparison else {}),
                    # A key is no member, so the run keeps the agent's name.
                    **(
                        {"created_by_agent": created_by_agent.name}
                        if created_by_agent
                        else {}
                    ),
                },
                cancel_requested=False,
                points_total=sum(item.point_count for item in bound),
                points_read=0,
                result_count=0,
                alarm_count=0,
                stats={},
                created_by=created_by,
                created_by_agent_id=created_by_agent.id if created_by_agent else None,
            )
        )
        return run_id

    async def list(
        self, query: RunListQuery, caller: User | Agent | None = None
    ) -> RunListPage:
        statement = select(DojoRun)
        if query.mine and caller is not None:
            statement = statement.where(
                made_by(caller, DojoRun.created_by, DojoRun.created_by_agent_id)
            )
        if query.dataset_id is not None:
            statement = statement.where(DojoRun.dataset_id == query.dataset_id)
        if query.status is not None:
            statement = statement.where(DojoRun.status == query.status)
        rows = (
            await self.session.scalars(
                statement.order_by(DojoRun.created_at.desc(), DojoRun.id)
                .offset(query.offset)
                .limit(query.limit + 1)
            )
        ).all()
        more = len(rows) > query.limit
        return RunListPage(
            items=[self._summary(row) for row in rows[: query.limit]],
            next_offset=query.offset + query.limit if more else None,
        )

    async def get(self, run_id: str) -> RunView:
        row = await self._row(run_id)
        config = row.config
        return RunView(
            **self._summary(row).model_dump(),
            definition=config["execution"]["definition"],
            bindings=[
                RunBinding(
                    slot_id=item["slot_id"],
                    series_id=item["id"],
                    series_name=item["name"],
                )
                for item in config["series"]
            ],
            alignment=RunAlignment.model_validate(config["alignment"]),
            cancel_requested=row.cancel_requested,
            stats=row.stats or {},
        )

    async def cancel(self, run_id: str, caller: User | Agent | None = None) -> RunView:
        """A queued run ends at once; a running one at the worker's next beat.
        A key cancels only a run it queued."""
        await require_application_writes(self.session)
        row = await self._row(run_id, lock=True)
        if isinstance(caller, Agent):
            _require_queued_by(row, caller)
        if row.status not in ACTIVE:
            raise ConflictError(f"The run has already {row.status}")
        request_cancel(row, datetime.now(UTC))
        await self.session.commit()
        return await self.get(run_id)

    async def remove(self, run_id: str, caller: User | Agent | None = None) -> None:
        """Delete a finished run. A key deletes only a run it queued that no
        waiting or accepted proposal and no monitor names as its test."""
        await require_application_writes(self.session)
        row = await self._row(run_id, lock=True)
        if isinstance(caller, Agent):
            _require_queued_by(row, caller)
        if row.status in ACTIVE:
            raise ConflictError("Cancel the run before deleting it")
        if isinstance(caller, Agent):
            await require_no_evidence(self.session, [row.id])
        # Results carry no foreign key (see DojoRunResult).
        await self.session.execute(
            delete(DojoRunResult).where(DojoRunResult.run_id == row.id)
        )
        await self.session.delete(row)
        await self.session.commit()
        if isinstance(caller, Agent):
            log_security_event(
                "dojo_run_deleted_by_agent", caller.name, {"run_id": run_id}
            )

    async def promote(self, run_id: str, request: RunPromote) -> RunPromotion:
        """Save the run's compiled design as a library template.

        Each slot comes back with the series it was bound to and, for a series
        copied from recorded history, that series' catalogue reading, so the
        monitor can start on the inputs the design was tested on.
        """
        row = await self._row(run_id)
        definition = PipelineDefinition.model_validate(
            row.config["execution"]["definition"]
        )
        bound = row.config["series"]
        readings = dict(
            (
                await self.session.execute(
                    select(DojoSeries.id, DojoSeries.reading_id).where(
                        DojoSeries.id.in_([item["id"] for item in bound])
                    )
                )
            ).all()
        )
        labels = {slot.id: slot.label for slot in definition.input_slots}
        pipeline = await PipelineLibrary(self.session).create(
            PipelineCreate(
                name=request.name,
                description=request.description,
                definition=definition,
            )
        )
        return RunPromotion(
            pipeline_id=pipeline.id,
            pipeline_name=pipeline.name,
            bindings=[
                PromotedBinding(
                    slot_id=item["slot_id"],
                    slot_label=labels.get(item["slot_id"], item["slot_id"]),
                    series_name=item["name"],
                    reading_id=readings.get(item["id"]),
                )
                for item in bound
            ],
        )

    async def results(self, run_id: str, query: RunResultsQuery) -> RunResultsPage:
        await self._row(run_id)
        statement = select(DojoRunResult).where(DojoRunResult.run_id == run_id)
        if query.after is not None:
            statement = statement.where(DojoRunResult.sequence > query.after)
        if query.alarm is not None:
            statement = statement.where(DojoRunResult.alarm.is_(query.alarm))
        rows = (
            await self.session.scalars(
                statement.order_by(DojoRunResult.sequence).limit(query.limit + 1)
            )
        ).all()
        items = [
            RunResult(
                sequence=row.sequence,
                timestamp=row.timestamp,
                phase=row.phase,
                score=row.score,
                threshold=row.threshold,
                alarm=row.alarm,
            )
            for row in rows[: query.limit]
        ]
        return RunResultsPage(
            items=items,
            next_after=items[-1].sequence if len(rows) > query.limit else None,
        )

    async def outline(self, run_id: str, query: RunOutlineQuery) -> RunOutline:
        """The results in equal stretches of time, each with its extremes.

        A chart draws a run of any length from these: the lowest and highest
        score per stretch keep every peak that a thinned list would lose.
        """
        row = await self._row(run_id)
        own = DojoRunResult.run_id == run_id
        first, last = (
            await self.session.execute(
                select(
                    func.min(DojoRunResult.timestamp),
                    func.max(DojoRunResult.timestamp),
                ).where(own)
            )
        ).one()
        strategy = result_kind(row.config["execution"]["definition"])
        if first is None:
            return RunOutline(
                run_id=run_id,
                strategy=strategy,
                start_at=None,
                end_at=None,
                bucket_seconds=0.0,
                buckets=[],
            )
        width = (last - first).total_seconds() / query.buckets
        # The last result falls on the end of the last stretch, not past it.
        bucket = (
            func.least(
                func.floor(
                    func.extract("epoch", DojoRunResult.timestamp - first) / width
                ),
                query.buckets - 1,
            ).cast(Integer)
            if width > 0
            else literal(0)
        ).label("bucket")
        rows = (
            await self.session.execute(
                select(
                    bucket,
                    func.count(),
                    func.min(DojoRunResult.score),
                    func.max(DojoRunResult.score),
                    func.min(DojoRunResult.threshold),
                    func.max(DojoRunResult.threshold),
                    func.count().filter(DojoRunResult.alarm),
                )
                .where(own)
                .group_by(bucket)
                .order_by(bucket)
            )
        ).all()
        return RunOutline(
            run_id=run_id,
            strategy=strategy,
            start_at=first,
            end_at=last,
            bucket_seconds=width,
            buckets=[
                OutlineBucket(
                    start_at=first + timedelta(seconds=index * width),
                    results=results,
                    score_min=score_min,
                    score_max=score_max,
                    threshold_min=threshold_min,
                    threshold_max=threshold_max,
                    alarms=alarms,
                )
                for (
                    index,
                    results,
                    score_min,
                    score_max,
                    threshold_min,
                    threshold_max,
                    alarms,
                ) in rows
            ],
        )

    async def steps(self, run_id: str) -> RunSteps:
        """What a few observations looked like at every step of the design.

        The worker samples them while it replays and stores them when the
        run ends, beside the run's settings.
        """
        row = await self._row(run_id)
        return RunSteps(run_id=run_id, samples=row.config.get(STEP_SAMPLES_KEY, []))

    async def _row(self, run_id: str, *, lock: bool = False) -> DojoRun:
        row = await self.session.get(
            DojoRun, run_id, with_for_update=lock, populate_existing=True
        )
        if row is None:
            raise NotFoundError("Run not found")
        return row

    @staticmethod
    def _summary(row: DojoRun) -> RunSummary:
        return RunSummary(
            id=row.id,
            dataset_id=row.dataset_id,
            name=row.name,
            status=cast(RunStatus, row.status),
            strategy=result_kind(row.config["execution"]["definition"]),
            points_total=row.points_total,
            points_read=row.points_read,
            result_count=row.result_count,
            alarm_count=row.alarm_count,
            error=row.error,
            created_by=row.created_by,
            created_by_agent=row.config.get("created_by_agent"),
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
            compares_calibration="calibration_comparison" in row.config,
            study_id=row.study_id,
        )


def compile_design(definition: PipelineDefinition):
    try:
        return compile_pipeline(definition)
    except ValueError as exc:
        raise ValidationError(bounded_utf8_text(str(exc), 4096)) from exc


def request_cancel(row: DojoRun, now: datetime) -> None:
    """End a waiting run now; a running one ends at the worker's next beat."""
    if row.status == "queued":
        row.status = "cancelled"
        row.finished_at = now
    else:
        row.cancel_requested = True


def _require_queued_by(row: DojoRun, agent: Agent) -> None:
    if row.created_by_agent_id != agent.id:
        raise ForbiddenError("A key cancels and deletes only the runs it queued")
