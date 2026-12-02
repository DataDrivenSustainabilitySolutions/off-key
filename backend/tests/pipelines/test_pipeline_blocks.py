"""Blocks: saved chains of steps, their limits, their routes and their library."""

from types import SimpleNamespace

import pytest
from off_key_api_gateway.providers import get_pipeline_blocks
from off_key_core.auth.permissions import Permission
from off_key_core.models.pipeline_blocks import ran_steps, require_block_steps
from off_key_core.schemas.pipelines import (
    MAX_BLOCK_BYTES,
    MAX_BLOCK_STEPS,
    MAX_BLOCKS,
    PipelineBlockCreate,
    PipelineBlockList,
    PipelineBlockStep,
)
from off_key_tactic_middleware.config.config import get_tactic_settings
from off_key_tactic_middleware.domain import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from off_key_tactic_middleware.domain import ValidationError as Refused
from off_key_tactic_middleware.services.pipelines import blocks as block_library
from off_key_tactic_middleware.services.pipelines.blocks import PipelineBlocks
from pydantic import ValidationError

from tests.support.dojo_studies import agent_named
from tests.support.gateway import gateway_app, member, returning
from tests.support.http import asgi_client
from tests.support.pipelines import chained

SCALE = {"component": "static.standard_scaler"}
POWER = {
    "component": "prepare.formula",
    "params": {"expression": "voltage * current", "name": "power"},
    "label": "Power",
}
STORED = {
    "id": "block-1",
    "name": "Power, scaled",
    "description": "",
    "steps": [
        {**POWER, "contract_version": 1},
        {**SCALE, "contract_version": 1, "params": {}, "label": None},
    ],
    "author": None,
    "author_kind": None,
    "study_id": None,
    "evidence": None,
    "created_at": "2026-11-12T09:00:00Z",
}


def block(name="Power, scaled", steps=(POWER, SCALE), **fields) -> PipelineBlockCreate:
    return PipelineBlockCreate(name=name, steps=list(steps), **fields)


def steps(*items) -> list[PipelineBlockStep]:
    return [PipelineBlockStep.model_validate(item) for item in items]


def test_a_block_holds_steps_that_take_and_give_features():
    require_block_steps(steps(POWER, SCALE, {"component": "adaptive.expected_value"}))

    # A detector ends a block, so the block scores.
    require_block_steps(steps(POWER, {"component": "rule.score"}))
    require_block_steps(steps(SCALE, {"component": "detector:pyod_iforest"}))
    with pytest.raises(ValueError, match="Isolation forest ends a block"):
        require_block_steps(steps({"component": "detector:pyod_iforest"}, SCALE))

    for component, reason in [
        ("features.merge", "cannot be part of a block"),
        ("source.aligned", "cannot be part of a block"),
        ("calibrate.fixed_split", "cannot be part of a block"),
        ("policy.martingale", "cannot be part of a block"),
        ("output.evidence", "cannot be part of a block"),
        ("prepare.unknown", "prepare.unknown is not a step this version offers"),
    ]:
        with pytest.raises(ValueError, match=reason):
            require_block_steps(steps(SCALE, {"component": component}))
    with pytest.raises(ValueError, match="not a step this version offers"):
        require_block_steps(steps({**SCALE, "contract_version": 2}))


def test_a_block_is_named_and_bounded():
    assert block(name="  Power, scaled  ").name == "Power, scaled"
    assert len(block(steps=[SCALE] * MAX_BLOCK_STEPS).steps) == MAX_BLOCK_STEPS

    with pytest.raises(ValidationError, match="Enter a block name"):
        block(name="   ")
    with pytest.raises(ValidationError):
        block(steps=[])
    with pytest.raises(ValidationError):
        block(steps=[SCALE] * (MAX_BLOCK_STEPS + 1))
    long = {"component": "prepare.formula", "params": {"expression": "x" * 1024}}
    with pytest.raises(ValidationError, match="at most 16 KiB of settings"):
        block(steps=[long] * MAX_BLOCK_STEPS)
    assert MAX_BLOCK_BYTES == 16 * 1024


DESIGNER = member("designer", permissions=[Permission.manage_monitors])


def api(blocks, caller=DESIGNER):
    return gateway_app(caller, overrides={get_pipeline_blocks: returning(blocks)})


class Library:
    """The block library, recording what it was asked."""

    def __init__(self):
        self.saved, self.removed = [], []

    async def list(self):
        return PipelineBlockList(items=[STORED])

    async def create(self, change, caller):
        self.saved.append(change)
        return STORED

    async def remove(self, identifier, caller):
        self.removed.append(identifier)


@pytest.mark.asyncio
async def test_the_api_serves_the_block_library():
    library = Library()
    async with asgi_client(api(library)) as client:
        listing = await client.get("/v1/pipeline-blocks")
        created = await client.post(
            "/v1/pipeline-blocks",
            json={"name": " Power, scaled ", "steps": [POWER, SCALE]},
        )
        deleted = await client.delete("/v1/pipeline-blocks/a%20b")
        unnamed = await client.post(
            "/v1/pipeline-blocks", json={"name": " ", "steps": [SCALE]}
        )

    assert listing.status_code == 200 and listing.json()["items"][0]["id"] == "block-1"
    assert created.status_code == 201 and created.json()["steps"][0]["label"] == "Power"
    assert library.saved == [block()]
    assert deleted.status_code == 204 and deleted.content == b""
    assert library.removed == ["a b"]
    assert unnamed.status_code == 422 and len(library.saved) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "error", "status"),
    [
        ("POST", ValueError("Isolation Forest cannot be part of a block."), 422),
        ("POST", ConflictError("A block named Power already exists."), 409),
        ("DELETE", ConflictError("Pipeline authoring is disabled"), 409),
        ("DELETE", NotFoundError("Block not found"), 404),
    ],
)
async def test_the_api_says_why_a_block_was_refused(method, error, status):
    async def fail(*_args):
        raise error

    library = SimpleNamespace(create=fail, remove=fail)
    async with asgi_client(api(library)) as client:
        response = await (
            client.post("/v1/pipeline-blocks", json={"name": "Power", "steps": [SCALE]})
            if method == "POST"
            else client.delete("/v1/pipeline-blocks/block-1")
        )

    assert (response.status_code, response.json()) == (status, {"detail": str(error)})


@pytest.mark.asyncio
async def test_any_member_lists_blocks_but_changes_need_manage_monitors():
    library = Library()
    body = {"name": "Power, scaled", "steps": [POWER, SCALE]}
    async with asgi_client(api(library, member("user"))) as client:
        listing = await client.get("/v1/pipeline-blocks")
        refused = [
            await client.post("/v1/pipeline-blocks", json=body),
            await client.delete("/v1/pipeline-blocks/block-1"),
        ]
    assert listing.status_code == 200, listing.text
    assert listing.json() == {"items": [STORED]}
    assert [response.status_code for response in refused] == [403, 403]
    assert library.saved == library.removed == []


@pytest.mark.asyncio
async def test_blocks_are_saved_listed_by_name_and_deleted(pipeline_database):
    async with pipeline_database() as session:
        library = PipelineBlocks(session)
        admin = await admin_of(session)
        scaled = await library.create(
            block(description="Power in standard units"), admin
        )
        await library.create(
            block(name="clip", steps=[{"component": "prepare.range"}]), admin
        )
        await library.create(block(name="Alpha", steps=[SCALE]), admin)

    async with pipeline_database() as session:
        library = PipelineBlocks(session)
        listed = (await library.list()).items
        assert [item.name for item in listed] == ["Alpha", "clip", "Power, scaled"]
        assert listed[2] == scaled
        assert scaled.description == "Power in standard units"
        assert (scaled.author, scaled.author_kind) == ("admin@example.com", "member")
        assert scaled.study_id is scaled.evidence is None
        assert [step.model_dump() for step in scaled.steps] == [
            {**POWER, "contract_version": 1},
            {**SCALE, "contract_version": 1, "params": {}, "label": None},
        ]

        await library.remove(scaled.id, admin)
        assert [item.name for item in (await library.list()).items] == ["Alpha", "clip"]
        with pytest.raises(NotFoundError, match="Block not found"):
            await library.remove(scaled.id, admin)


@pytest.mark.asyncio
async def test_a_block_name_is_taken_once_and_the_library_is_bounded(
    pipeline_database, monkeypatch
):
    async with pipeline_database() as session:
        library = PipelineBlocks(session)
        admin = await admin_of(session)
        await library.create(block(), admin)
        with pytest.raises(ConflictError, match="A block named Power, scaled already"):
            await library.create(block(steps=[SCALE]), admin)
        with pytest.raises(ValueError, match="cannot be part of a block"):
            await library.create(
                block(name="Model", steps=[{"component": "policy.threshold"}]), admin
            )

        monkeypatch.setattr(block_library, "MAX_BLOCKS", 2)
        await library.create(block(name="Second"), admin)
        with pytest.raises(ConflictError, match="The library holds 2 blocks"):
            await library.create(block(name="Third"), admin)
        assert len((await library.list()).items) == 2
    assert MAX_BLOCKS == 100


@pytest.mark.asyncio
async def test_blocks_are_not_changed_while_authoring_is_off(
    pipeline_database, monkeypatch
):
    async with pipeline_database() as session:
        library = PipelineBlocks(session)
        admin = await admin_of(session)
        saved = await library.create(block(), admin)
        monkeypatch.setenv("TACTIC_PIPELINE_AUTHORING_ENABLED", "false")
        get_tactic_settings.cache_clear()

        with pytest.raises(ConflictError, match="authoring is disabled"):
            await library.create(block(name="Other"), admin)
        with pytest.raises(ConflictError, match="authoring is disabled"):
            await library.remove(saved.id, admin)
        assert [item.id for item in (await library.list()).items] == [saved.id]


async def admin_of(session):
    """A member as the library reads one: by email."""
    return SimpleNamespace(email="admin@example.com")


SCORER = [
    {
        "component": "prepare.rolling",
        "params": {"apply_to": ["a"], "statistic": "std", "window_size": 6},
    },
    {"component": "rule.score"},
]


def test_a_study_ran_a_block_when_a_path_holds_its_steps_in_order():
    ran = chained(
        steps=[
            ("smooth", "prepare.smooth", {}),
            (
                "spread",
                "prepare.rolling",
                {"apply_to": ["a"], "statistic": "std", "window_size": 6},
            ),
        ]
    )
    for node in ran.nodes:
        if node.id == "detector":
            node.component, node.params = "rule.score", {}
    assert ran_steps(ran, steps(*SCORER))
    assert ran_steps(ran, steps(SCORER[0]))
    # Other settings, another order or a step the design lacks are another block.
    wider = {**SCORER[0], "params": {**SCORER[0]["params"], "window_size": 12}}
    assert not ran_steps(ran, steps(wider, SCORER[1]))
    assert not ran_steps(ran, steps(SCORER[1], SCORER[0]))
    assert not ran_steps(ran, steps(SCALE, *SCORER))


def finished(definition, *, complete=True, headline="catches rising noise from x2"):
    async def get_study(self, study_id, *, calculate=False):
        if study_id != "study-1":
            raise NotFoundError("Study not found")
        return SimpleNamespace(
            name="Noise study",
            complete=complete,
            definition=definition.model_dump(mode="json"),
            protocol=SimpleNamespace(headline=headline) if headline else None,
        )

    return get_study


@pytest.mark.asyncio
async def test_a_key_saves_a_scoring_block_with_the_study_that_tested_it(
    pipeline_database, monkeypatch
):
    ran = chained(steps=[("spread", "prepare.rolling", SCORER[0]["params"])])
    for node in ran.nodes:
        if node.id == "detector":
            node.component, node.params = "rule.score", {}
    monkeypatch.setattr(block_library.DojoSuites, "get_study", finished(ran))
    agent = await agent_named(pipeline_database, "Designer agent")
    scorer = block(name="Spread score", steps=SCORER)
    async with pipeline_database() as session:
        library = PipelineBlocks(session)
        with pytest.raises(Refused, match="with the Dojo study that tested"):
            await library.create(scorer, agent)
        for study, said in [
            ("study-0", "There is no study study-0"),
            ("study-1", "ran another design"),
        ]:
            other = scorer if study == "study-0" else block(steps=[SCALE])
            with pytest.raises(Refused, match=said):
                await library.create(
                    other.model_copy(update={"study_id": study}), agent
                )

        saved = await library.create(
            scorer.model_copy(update={"study_id": "study-1"}), agent
        )
        assert (saved.author, saved.author_kind) == ("Designer agent", "agent")
        assert (saved.study_id, saved.evidence) == (
            "study-1",
            "catches rising noise from x2",
        )
        # A key deletes its own blocks, and no member's.
        theirs = await library.create(block(), await admin_of(session))
        with pytest.raises(ForbiddenError, match="only the blocks it saved"):
            await library.remove(theirs.id, agent)
        await library.remove(saved.id, agent)
        assert [item.name for item in (await library.list()).items] == [theirs.name]

    monkeypatch.setattr(
        block_library.DojoSuites, "get_study", finished(ran, complete=False)
    )
    async with pipeline_database() as session:
        with pytest.raises(Refused, match="has not finished"):
            await PipelineBlocks(session).create(
                scorer.model_copy(update={"study_id": "study-1"}), agent
            )
    monkeypatch.setattr(
        block_library.DojoSuites, "get_study", finished(ran, headline=None)
    )
    async with pipeline_database() as session:
        plain = await PipelineBlocks(session).create(
            scorer.model_copy(update={"study_id": "study-1"}), agent
        )
        assert plain.evidence == "Tested in study Noise study."
