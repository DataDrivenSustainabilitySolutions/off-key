"""Monitors that ended, what they left behind, and erasing it.

Stopping or deleting a monitor removes its service row and keeps its run,
evidence and alarms. A monitor that was replaced, by an update or a release,
lives on in its successor run, so only the last run of a chain counts as an
ended monitor, and erasing it erases every run of that chain. A replacement
takes over only once it starts retiring its predecessor; one that failed
before then leaves its predecessor a monitor of its own.
"""

from dataclasses import dataclass
from typing import Any

from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Anomaly,
    MemberFavorite,
    MonitoringEvidence,
    MonitoringService,
)
from off_key_core.db.pipelines import (
    MonitorEventRecord,
    PipelineActivation,
    PipelineRun,
)
from off_key_core.utils.timestamps import as_utc
from sqlalchemy import ColumnElement, Select, delete, func, select, update
from sqlalchemy.orm import aliased

from ...domain import ConflictError, NotFoundError
from ..pipelines.history import origins
from .radar_status import name_inputs_by_reading

MAX_ENDED = 200


@dataclass(frozen=True)
class EndedData:
    """What erasing an ended monitor removes."""

    alarms: int
    results: int
    runs: int


def _took_over(run_id: Any) -> ColumnElement[bool]:
    """Whether the run's activation started retiring the run it replaces."""
    return (
        select(PipelineActivation.id)
        .where(
            PipelineActivation.run_id == run_id,
            PipelineActivation.retirement_started.is_(True),
        )
        .exists()
    )


def _ended_runs() -> Select:
    successor = aliased(PipelineRun)
    return (
        select(PipelineRun)
        .outerjoin(MonitoringService, MonitoringService.id == PipelineRun.service_id)
        .where(
            MonitoringService.id.is_(None),
            PipelineRun.ended_at.is_not(None),
            PipelineRun.status != "cancelled",
            ~select(successor.id)
            .where(
                successor.predecessor_run_id == PipelineRun.id,
                _took_over(successor.id),
            )
            .exists(),
        )
    )


def _reading_ids(run: PipelineRun) -> list[str]:
    readings = (run.binding_metadata or {}).get("readings") or []
    if readings:
        return list(dict.fromkeys(item["reading_id"] for item in readings))
    inputs = (run.execution or {}).get("inputs") or []
    return list(dict.fromkeys(item["reading_id"] for item in inputs))


def ended_summary(run: PipelineRun, origin=None) -> dict[str, Any]:
    launch = run.launch_config or {}
    monitoring = launch.get("monitoring") or {}
    pipeline = launch.get("pipeline") or {}
    final = {
        "message_count": 0,
        "processed_message_count": 0,
        "is_stale": False,
        **(
            name_inputs_by_reading(run.final_status or {}, pipeline.get("bindings"))
            or {}
        ),
        "stage": "stopped",
    }
    final.pop("pipeline_state", None)
    return {
        "id": run.service_id,
        "display_name": launch.get("display_name"),
        "monitoring_strategy": monitoring.get("strategy"),
        "model_type": monitoring.get("model_type"),
        "stream_ids": _reading_ids(run),
        "status": False,
        "operational_status": final,
        "shadow": bool(launch.get("shadow")),
        "created_at": as_utc(run.created_at).isoformat(),
        "ended_at": as_utc(run.ended_at).isoformat() if run.ended_at else None,
        "origin": origin.model_dump(mode="json") if origin is not None else None,
    }


class EndedMonitors:
    def __init__(self, session):
        self.session = session

    async def recent(self, limit: int = MAX_ENDED) -> list[dict[str, Any]]:
        """Ended monitors, the most recently ended first."""
        runs = (
            await self.session.scalars(
                _ended_runs()
                .order_by(PipelineRun.ended_at.desc(), PipelineRun.id)
                .limit(limit)
            )
        ).all()
        found = await origins(self.session, [run.service_id for run in runs])
        return [ended_summary(run, found.get(run.service_id)) for run in runs]

    async def _chain(self, service_id: str, *, lock: bool = False) -> list[PipelineRun]:
        """The ended monitor's last run, then every run it replaced."""
        if await self.session.get(MonitoringService, service_id) is not None:
            raise ConflictError("This monitor still runs. Stop it before erasing data.")
        statement = _ended_runs().where(PipelineRun.service_id == service_id)
        if lock:
            statement = statement.with_for_update(of=PipelineRun)
        last = await self.session.scalar(statement)
        if last is None:
            raise NotFoundError("No ended monitor has this ID.")
        chain = [last]
        while chain[-1].predecessor_run_id is not None and await self.session.scalar(
            select(_took_over(chain[-1].id))
        ):
            previous = await self.session.get(
                PipelineRun, chain[-1].predecessor_run_id, with_for_update=lock
            )
            if previous is None:
                break
            if await self.session.get(MonitoringService, previous.service_id):
                raise ConflictError(
                    "A monitor this one replaced still runs. Stop it before "
                    "erasing data."
                )
            chain.append(previous)
        return chain

    async def _counts(self, service_ids: list[str]) -> tuple[int, int]:
        alarms = await self.session.scalar(
            select(func.count())
            .select_from(Anomaly)
            .where(Anomaly.service_id.in_(service_ids))
        )
        results = await self.session.scalar(
            select(func.count())
            .select_from(MonitoringEvidence)
            .where(MonitoringEvidence.service_id.in_(service_ids))
        )
        return alarms or 0, results or 0

    async def data(self, service_id: str) -> EndedData:
        """What erasing this ended monitor would remove."""
        chain = await self._chain(service_id)
        alarms, results = await self._counts([run.service_id for run in chain])
        return EndedData(alarms=alarms, results=results, runs=len(chain))

    async def erase(self, service_id: str) -> EndedData:
        """Erase an ended monitor's results, alarms, runs and history."""
        await require_application_writes(self.session)
        chain = await self._chain(service_id, lock=True)
        service_ids = [run.service_id for run in chain]
        run_ids = [run.id for run in chain]
        alarms, results = await self._counts(service_ids)
        await self.session.execute(
            delete(MonitoringEvidence).where(
                MonitoringEvidence.service_id.in_(service_ids)
            )
        )
        await self.session.execute(
            delete(Anomaly).where(Anomaly.service_id.in_(service_ids))
        )
        await self.session.execute(
            delete(MonitorEventRecord).where(
                MonitorEventRecord.service_id.in_(service_ids)
            )
        )
        await self.session.execute(
            delete(MemberFavorite).where(
                MemberFavorite.kind == "monitor",
                MemberFavorite.item_id.in_(service_ids),
            )
        )
        await self.session.execute(
            delete(PipelineActivation).where(PipelineActivation.run_id.in_(run_ids))
        )
        # Runs point at the run they replaced; drop the links before the rows.
        await self.session.execute(
            update(PipelineRun)
            .where(PipelineRun.id.in_(run_ids))
            .values(predecessor_run_id=None)
        )
        await self.session.execute(
            delete(PipelineRun).where(PipelineRun.id.in_(run_ids))
        )
        await self.session.commit()
        return EndedData(alarms=alarms, results=results, runs=len(chain))
