"""Labelled datasets, suites and finished runs for tests of studies and experiments."""

from datetime import UTC, datetime, timedelta

from off_key_core.auth.agents import agent_key_digest, new_agent_key
from off_key_core.db.models import Agent, DojoRun, DojoRunResult
from off_key_core.schemas.dojo import CsvImportQuery, LabelCreate
from off_key_tactic_middleware.services.dojo.datasets import DojoDatasets
from off_key_tactic_middleware.services.dojo.labels import DojoLabels

from tests.support.pipelines import chained

T0 = datetime(2024, 1, 1, tzinfo=UTC)
MINUTES = 120


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


async def labelled(factory, creator, name, label_at, columns="x"):
    """A dataset of one value a minute with one label of five minutes."""
    width = len(columns.split(","))
    rows = "\n".join(
        f"{at(i).isoformat()}," + ",".join([str(i % 7)] * width) for i in range(MINUTES)
    )
    async with factory() as session:
        view = await DojoDatasets(session).import_csv(
            f"time,{columns}\n{rows}\n".encode(),
            CsvImportQuery(name=name),
            created_by=creator,
        )
        await DojoLabels(session).create(
            view.id,
            LabelCreate(start_at=at(label_at), end_at=at(label_at + 5)),
            created_by=creator,
        )
    return view


async def finish(factory, run_id, peak_at):
    """Let a queued run succeed with one score a minute, peaking at ``peak_at``."""
    async with factory() as session:
        run = await session.get(DojoRun, run_id)
        run.status = "succeeded"
        run.result_count = MINUTES - 10
        run.points_read = run.points_total
        session.add_all(
            DojoRunResult(
                run_id=run_id,
                sequence=minute,
                timestamp=at(minute),
                phase="ready",
                score=1.0 if peak_at <= minute <= peak_at + 5 else 0.1 + minute / 1000,
                threshold=None,
                alarm=peak_at <= minute <= peak_at + 5,
            )
            for minute in range(10, MINUTES)
        )
        await session.commit()


async def agent_named(factory, name):
    async with factory() as session:
        agent = Agent(
            name=name, key_hash=agent_key_digest(new_agent_key()), key_hint="abcd"
        )
        session.add(agent)
        await session.commit()
        return agent


def one_input():
    return chained(slots=("value",))
