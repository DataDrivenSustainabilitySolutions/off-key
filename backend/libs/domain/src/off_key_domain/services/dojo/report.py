"""A finished test as one report: its metrics, its alarms and the results
around them, with the labels the caller may see.

Members and keys read the same report over HTTP; the MCP tools only
format it.
"""

from bisect import bisect_right
from collections.abc import Sequence

from off_key_core.db.models import Agent, DojoRun, DojoRunResult, User
from off_key_core.schemas.dojo import (
    AlarmExcerpt,
    LabelOutcome,
    ReportAlarm,
    ReportAlarms,
    RunReport,
    RunResult,
)
from sqlalchemy import select

from .diagnostics import ALARM_EPISODES, MAX_COMPARED_EPISODES
from .labels import dataset_row, labels_hidden
from .metrics import DojoMetrics

LISTED_ALARMS = 20
EXCERPTS = 5
AROUND = 6
EXCERPT_RESULTS = 60


def _labelled(alarm: ReportAlarm, labels: Sequence[LabelOutcome]) -> bool:
    """Whether the alarm overlaps a label; labels are in time order and never
    overlap each other."""
    index = bisect_right([label.start_at for label in labels], alarm.end) - 1
    return index >= 0 and alarm.start <= labels[index].end_at


class DojoReports:
    def __init__(self, session):
        self.session = session

    async def run(self, run_id: str, caller: User | Agent | None) -> RunReport:
        metrics = await DojoMetrics(self.session).run(run_id, caller)
        dataset_id = (
            await self.session.execute(
                select(DojoRun.dataset_id).where(DojoRun.id == run_id)
            )
        ).scalar_one()
        dataset = await dataset_row(self.session, dataset_id)
        hidden = labels_hidden(dataset, caller)
        rows = (
            await self.session.execute(
                ALARM_EPISODES,
                {"run_id": run_id, "limit": MAX_COMPARED_EPISODES + 1},
            )
        ).all()
        alarms = [
            ReportAlarm(
                start=start,
                end=end,
                results=results,
                first_sequence=first,
                last_sequence=last,
                false_alarm=None,
            )
            for start, end, results, first, last in rows[:MAX_COMPARED_EPISODES]
        ]
        if metrics.labels:
            for alarm in alarms:
                alarm.false_alarm = not _labelled(alarm, metrics.labels)
            alarms.sort(key=lambda alarm: not alarm.false_alarm)
        seconds = metrics.evaluated_seconds
        return RunReport(
            run_id=run_id,
            labels_hidden=hidden,
            metrics=metrics,
            alarms=ReportAlarms(
                count=len(alarms),
                per_day=round(len(alarms) * 86400 / seconds, 2) if seconds else None,
                complete=len(rows) <= MAX_COMPARED_EPISODES,
                listed=alarms[:LISTED_ALARMS],
                excerpts=[
                    AlarmExcerpt(
                        start=alarm.start, results=await self._around(run_id, alarm)
                    )
                    for alarm in alarms[:EXCERPTS]
                ],
            ),
        )

    async def _around(self, run_id: str, alarm: ReportAlarm) -> list[RunResult]:
        first = max(alarm.first_sequence - AROUND, 0)
        span = alarm.last_sequence + AROUND - first + 1
        rows = await self.session.scalars(
            select(DojoRunResult)
            .where(DojoRunResult.run_id == run_id, DojoRunResult.sequence >= first)
            .order_by(DojoRunResult.sequence)
            .limit(min(span, EXCERPT_RESULTS))
        )
        return [
            RunResult(
                sequence=row.sequence,
                timestamp=row.timestamp,
                phase=row.phase,
                score=row.score,
                threshold=row.threshold,
                alarm=row.alarm,
            )
            for row in rows
        ]
