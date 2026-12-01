"""Where a run alarms against its labels, and what its learning policy held back.

A design that learns a fault as normal stops alarming inside it and alarms
again once it ends, so a run's alarms are split three ways: inside each label,
in the stretch after it, and on clean data. The stretch after a label lasts as
long as the label did, and ends at the next label.

A design whose learning policy holds observations back from the detectors
marks those results as withheld; stretches of them in a row are its episodes.
The run's metrics scan counts the alarms of each region; the withheld
stretches are aggregated in PostgreSQL, one row per stretch at most.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from off_key_core.db.models import DojoRunResult
from off_key_core.schemas.dojo import AlarmRegions, LearningMetrics
from sqlalchemy import func, select

# A result at a label's end lies inside it, so its after stretch starts here.
AFTER_GAP = timedelta(microseconds=1)


@dataclass(frozen=True)
class Region:
    """One label's inside or after stretch, ends included."""

    label: int
    after: bool
    start: datetime
    end: datetime


def regions(labels: Sequence[tuple[datetime, datetime]]) -> list[Region]:
    """Each label and the stretch after it, in time order; labels must not overlap."""
    found = []
    for index, (start, end) in enumerate(labels):
        found.append(Region(index, False, start, end))
        after_end = end + (end - start)
        if index + 1 < len(labels):
            after_end = min(after_end, labels[index + 1][0] - AFTER_GAP)
        if after_end > end:
            found.append(Region(index, True, end + AFTER_GAP, after_end))
    return found


@dataclass(frozen=True)
class RegionAlarms:
    """Alarm shares per label and over the run."""

    inside: list[float | None]
    after: list[float | None]
    overall: AlarmRegions


def _share(alarms: int, scored: int) -> float | None:
    return alarms / scored if scored else None


def region_alarms(
    found: Sequence[Region],
    label_count: int,
    counts: Mapping[int, tuple[int, int]],
) -> RegionAlarms:
    """Alarm shares from (scored, alarms) per region: 0 is clean data and
    ``n`` the nth of ``found``."""
    inside: list[float | None] = [None] * label_count
    after: list[float | None] = [None] * label_count
    totals = {False: [0, 0], True: [0, 0]}
    for position, item in enumerate(found, start=1):
        scored, alarms = counts.get(position, (0, 0))
        (after if item.after else inside)[item.label] = _share(alarms, scored)
        totals[item.after][0] += scored
        totals[item.after][1] += alarms
    clean = counts.get(0, (0, 0))
    return RegionAlarms(
        inside=inside,
        after=after,
        overall=AlarmRegions(
            clean=_share(clean[1], clean[0]),
            inside=_share(totals[False][1], totals[False][0]),
            after=_share(totals[True][1], totals[True][0]),
        ),
    )


async def learning_metrics(session, run_id: str) -> LearningMetrics:
    """Scored results the learning policy withheld, and their stretches in a row.

    Results are numbered without gaps, so a stretch is where the sequence
    minus the withheld results' own count stays the same.
    """
    of_run = DojoRunResult.run_id == run_id
    scored = await session.scalar(
        select(func.count()).where(of_run, DojoRunResult.score.is_not(None))
    )
    numbered = (
        select(
            (
                DojoRunResult.sequence
                - func.row_number().over(order_by=DojoRunResult.sequence)
            ).label("stretch")
        )
        .where(of_run, DojoRunResult.withheld)
        .subquery()
    )
    lengths = (
        select(func.count().label("length"))
        .select_from(numbered)
        .group_by(numbered.c.stretch)
        .subquery()
    )
    episodes, withheld, middle, longest = (
        await session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(lengths.c.length), 0),
                func.percentile_cont(0.5).within_group(lengths.c.length),
                func.max(lengths.c.length),
            )
        )
    ).one()
    return LearningMetrics(
        withheld=int(withheld),
        withheld_share=_share(int(withheld), int(scored or 0)),
        episodes=int(episodes),
        median_episode_results=None if middle is None else float(middle),
        longest_episode_results=None if longest is None else int(longest),
    )
