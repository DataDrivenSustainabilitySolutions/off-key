"""An agent's key deletes the Dojo datasets it made, and nothing else."""

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from off_key_core.auth.agents import agent_key_digest, new_agent_key
from off_key_core.db.models import Agent, DojoDataset
from off_key_core.schemas.dojo import CsvImportQuery, DatasetListQuery
from off_key_domain.errors import ForbiddenError
from off_key_domain.services.dojo.datasets import DojoDatasets
from sqlalchemy import func, select

from tests.support.dojo import create_dojo_tables
from tests.support.env import set_auth_env
from tests.support.membership import bootstrap

T0 = datetime(2024, 1, 1, tzinfo=UTC)


@pytest_asyncio.fixture
async def sessions(member_database, monkeypatch):
    set_auth_env(monkeypatch)
    engine, factory = member_database
    async with engine.begin() as connection:
        await connection.run_sync(create_dojo_tables)
    return engine, factory


async def agent_named(factory, name: str) -> Agent:
    async with factory() as session:
        agent = Agent(
            name=name, key_hash=agent_key_digest(new_agent_key()), key_hint="abcd"
        )
        session.add(agent)
        await session.commit()
        return agent


async def made(factory, *, member: int | None = None, agent: Agent | None = None):
    """A small dataset, made by a member or by an agent's key."""
    rows = "\n".join(
        f"{(T0 + timedelta(minutes=i)).isoformat()},{i % 7},{i % 5},{20 + i % 3}"
        for i in range(20)
    )
    async with factory() as session:
        return await DojoDatasets(session).import_csv(
            f"time,u,i,t\n{rows}\n".encode(),
            CsvImportQuery(name="Old trips"),
            created_by=member,
            created_by_agent=agent,
        )


async def count(factory, table) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(table))


@pytest.mark.asyncio
async def test_a_key_lists_and_deletes_only_what_it_made(sessions):
    _engine, factory = sessions
    member = await bootstrap(factory)
    mine, other = await agent_named(factory, "Night"), await agent_named(factory, "Day")
    own = await made(factory, agent=mine)
    theirs = await made(factory, agent=other)
    members = await made(factory, member=member)
    assert (own.created_by, own.created_by_agent) == (None, "Night")

    async with factory() as session:
        datasets = DojoDatasets(session)
        listed = await datasets.list(DatasetListQuery(mine=True), caller=mine)
        assert [item.id for item in listed.items] == [own.id]
        for forbidden in (theirs.id, members.id):
            with pytest.raises(ForbiddenError):
                await datasets.remove(forbidden, caller=mine)
        await datasets.remove(own.id, caller=mine)

    assert await count(factory, DojoDataset) == 2
