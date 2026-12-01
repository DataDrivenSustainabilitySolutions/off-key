"""Where a run alarms against its labels, and what its learning policy held back.

A run's alarms are split by where they lie against each label: in the stretch
before it, inside it, in the stretch after it, or on clean data away from
every label. The stretches before and after a label last as long as the label
did, and never reach into a neighbour's; after takes precedence over before.
Alarms before a label show early warning or a noisy lead-in, alarms after it
show a design that learned the fault and now finds the normal data unusual.

A design whose learning policy holds observations back from the detectors
marks those results as withheld; stretches of them in a row are its episodes.
The run's metrics scan counts the alarms of each region; the withheld
stretches are aggregated in PostgreSQL, one row per stretch at most.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from off_key_core.db.models import DojoRunResult
from off_key_core.schemas.dojo import AlarmRegions, LearningMetrics
from sqlalchemy import func, select

# A result at a label's edge lies inside it, so its neighbours start one tick
# away.
GAP = timedelta(microseconds=1)
Place = Literal["before", "inside", "after"]
PLACES: tuple[Place, ...] = ("before", "inside", "after")


@dataclass(frozen=True)
class Region:
    """One label's stretch before, inside or after it, ends included."""

    label: int
    place: Place
    start: datetime
    end: datetime


def regions(labels: Sequence[tuple[datetime, datetime]]) -> list[Region]:
    """Each label's stretches in time order; labels must not overlap."""
    found: list[Region] = []
    for index, (start, end) in enumerate(labels):
        length = end - start
        before_start = start - length
        if found:
            before_start = max(before_start, found[-1].end + GAP)
        if before_start < start - GAP:
            found.append(Region(index, "before", before_start, start - GAP))
        found.append(Region(index, "inside", start, end))
        after_end = end + length
        if index + 1 < len(labels):
            after_end = min(after_end, labels[index + 1][0] - GAP)
        if after_end > end:
            found.append(Region(index, "after", end + GAP, after_end))
    return found


@dataclass(frozen=True)
class RegionAlarms:
    """Alarm shares per label, by place, and over the run."""

    shares: dict[Place, list[float | None]]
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
    shares: dict[Place, list[float | None]] = {
        place: [None] * label_count for place in PLACES
    }
    totals = {place: [0, 0] for place in PLACES}
    for position, item in enumerate(found, start=1):
        scored, alarms = counts.get(position, (0, 0))
        shares[item.place][item.label] = _share(alarms, scored)
        totals[item.place][0] += scored
        totals[item.place][1] += alarms
    clean = counts.get(0, (0, 0))
    return RegionAlarms(
        shares=shares,
        overall=AlarmRegions(
            clean=_share(clean[1], clean[0]),
            **{place: _share(totals[place][1], totals[place][0]) for place in PLACES},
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
