"""Investigations: a question, an append-only record of how it was answered,
and a member's review."""

import pytest
import pytest_asyncio
from off_key_core.db.models import User
from off_key_core.schemas.dojo import (
    EntryCreate,
    InvestigationCreate,
    InvestigationListQuery,
    RunCreate,
)
from off_key_tactic_middleware.domain import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from off_key_tactic_middleware.services.dojo.investigations import (
    DojoInvestigations,
    status_of,
)
from off_key_tactic_middleware.services.dojo.runs import DojoRuns
from pydantic import ValidationError as SchemaError

from tests.support.dojo import create_dojo_tables
from tests.support.dojo_studies import agent_named, at, labelled, one_input
from tests.support.env import set_auth_env
from tests.support.membership import bootstrap


@pytest_asyncio.fixture
async def sessions(member_database, monkeypatch):
    set_auth_env(monkeypatch)
    engine, factory = member_database
    async with engine.begin() as connection:
        await connection.run_sync(create_dojo_tables)
    return engine, factory


def entry(kind, text="seen", **fields):
    return EntryCreate.model_validate({"kind": kind, "text": text, **fields})


def test_a_record_reads_as_a_status():
    assert status_of([]) == "open"
    assert status_of([("protocol", None), ("evidence", None)]) == "open"
    assert status_of([("conclusion", None)]) == "concluded"
    assert status_of([("conclusion", None), ("review", "question")]) == "questioned"
    # A new conclusion waits for a new review.
    assert (
        status_of([("conclusion", None), ("review", "reject"), ("conclusion", None)])
        == "concluded"
    )
    assert (
        status_of([("conclusion", None), ("review", "question"), ("review", "accept")])
        == "accepted"
    )


def test_each_kind_takes_its_own_fields():
    assert entry("note").kind == "note"
    with pytest.raises(
        SchemaError,
        match="A note entry takes no run_id: run_id belongs to evidence or case",
    ):
        entry("note", run_id="r")
    with pytest.raises(
        SchemaError, match="An evidence entry takes no reading: reading belongs to case"
    ):
        entry("evidence", run_id="r", reading="supports")
    with pytest.raises(SchemaError, match="one experiment, study or run"):
        entry("evidence")
    with pytest.raises(SchemaError, match="one experiment, study or run"):
        entry("evidence", run_id="r", study_id="s")
    with pytest.raises(SchemaError, match="belong to an experiment"):
        entry("evidence", run_id="r", metric="scores.vus_pr")
    with pytest.raises(SchemaError, match="two objectives"):
        entry("evidence", experiment_id="e", objectives=["scores.vus_pr:max"])
    with pytest.raises(SchemaError, match="no objective"):
        entry("evidence", experiment_id="e", objectives=["a:up", "b:max"])
    with pytest.raises(SchemaError, match="names a run, a start and an end"):
        entry("case", run_id="r", reading="supports")
    with pytest.raises(SchemaError, match="ends after it starts"):
        entry("case", run_id="r", start_at=at(5), end_at=at(5), reading="unclear")
    with pytest.raises(SchemaError, match="supports or contradicts"):
        entry("case", run_id="r", start_at=at(5), end_at=at(9))
    with pytest.raises(SchemaError, match="accepts, questions or rejects"):
        entry("review")
    with pytest.raises(SchemaError, match="A review entry takes no proposal_id"):
        entry("review", verdict="accept", proposal_id="p")


async def a_run(factory, creator, agent=None):
    dataset = await labelled(factory, creator, "Pump", 50)
    async with factory() as session:
        return await DojoRuns(session).create(
            RunCreate(
                dataset_id=dataset.id,
                definition=one_input(),
                bindings={"value": dataset.series[0].id},
            ),
            created_by=None if agent else creator,
            created_by_agent=agent,
        )


async def test_the_record_keeps_order_authors_and_what_it_cites(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    run = await a_run(factory, creator)
    agent = await agent_named(factory, "Scout")
    critic = await agent_named(factory, "Critic")
    async with factory() as session:
        member = await session.get(User, creator)
        service = DojoInvestigations(session)
        opened = await service.create(
            InvestigationCreate(
                question="Does a monitor learn a fault as normal?",
                context="Seen on pump 3",
            ),
            agent,
        )
        assert opened.status == "open" and opened.created_by_agent == "Scout"
        await service.add_entry(
            opened.id, entry("protocol", "Replay with and without learning"), agent
        )
        await service.add_entry(
            opened.id, entry("evidence", "Alarms stop", run_id=run.id), agent
        )
        await service.add_entry(
            opened.id,
            entry(
                "case",
                "The alarm stops after two minutes",
                run_id=run.id,
                start_at=at(50),
                end_at=at(60),
                reading="supports",
            ),
            critic,
        )
        with pytest.raises(ForbiddenError, match="Only who opened"):
            await service.add_entry(opened.id, entry("conclusion", "Yes"), critic)
        with pytest.raises(ConflictError, match="no conclusion"):
            await service.add_entry(
                opened.id, entry("review", verdict="accept"), member
            )
        concluded = await service.add_entry(
            opened.id, entry("conclusion", "Yes"), agent
        )
        assert concluded.status == "concluded"
        with pytest.raises(ForbiddenError, match="Only a member reviews"):
            await service.add_entry(opened.id, entry("review", verdict="accept"), agent)
        reviewed = await service.add_entry(
            opened.id, entry("review", "Show a second pump", verdict="question"), member
        )
        with pytest.raises(NotFoundError, match="No run nope"):
            await service.add_entry(opened.id, entry("evidence", run_id="nope"), agent)
        with pytest.raises(ValidationError, match="No metric 'nope'"):
            await service.add_entry(
                opened.id,
                entry("evidence", experiment_id="e", metric="nope"),
                agent,
            )
        waiting = await service.list_investigations(
            InvestigationListQuery(status="questioned")
        )
        mine = await service.list_investigations(
            InvestigationListQuery(mine=True), critic
        )
    assert reviewed.status == "questioned"
    assert [item.kind for item in reviewed.record] == [
        "protocol",
        "evidence",
        "case",
        "conclusion",
        "review",
    ]
    assert [item.position for item in reviewed.record] == [1, 2, 3, 4, 5]
    case = reviewed.record[2]
    assert (case.author, case.by_agent, case.reading) == ("Critic", True, "supports")
    assert case.dataset_id == run.dataset_id and not case.missing
    assert reviewed.record[4].author == "admin@example.com"
    assert not reviewed.record[4].by_agent
    assert reviewed.entries == {
        "protocol": 1,
        "evidence": 1,
        "case": 1,
        "conclusion": 1,
        "review": 1,
    }
    assert [item.id for item in waiting.items] == [opened.id]
    assert mine.items == []


async def test_a_deleted_run_is_marked_missing_and_a_reviewed_record_stays(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    agent = await agent_named(factory, "Scout")
    other = await agent_named(factory, "Other")
    run = await a_run(factory, creator, agent)
    async with factory() as session:
        member = await session.get(User, creator)
        service = DojoInvestigations(session)
        opened = await service.create(InvestigationCreate(question="Why?"), agent)
        await service.add_entry(opened.id, entry("evidence", run_id=run.id), agent)
        await DojoRuns(session).cancel(run.id, agent)
        with pytest.raises(ConflictError, match="investigation names this test"):
            await DojoRuns(session).remove(run.id, agent)
        await DojoRuns(session).remove(run.id, member)
        view = await service.get(opened.id)
        assert view.record[0].missing and view.record[0].dataset_id is None
        with pytest.raises(ForbiddenError, match="only the investigations it made"):
            await service.remove(opened.id, other)
        await service.add_entry(opened.id, entry("conclusion", "Because"), agent)
        await service.add_entry(opened.id, entry("review", verdict="reject"), member)
        with pytest.raises(ConflictError, match="reviewed this investigation"):
            await service.remove(opened.id, agent)
        await service.remove(opened.id, member)
        with pytest.raises(NotFoundError):
            await service.get(opened.id)
