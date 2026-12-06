"""The block library: named chains of steps the composer copies into designs."""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

from off_key_core.db.models import Agent, PipelineBlock, User
from off_key_core.models.pipeline_blocks import ran_steps, require_block_steps
from off_key_core.schemas.pipelines import (
    MAX_BLOCKS,
    PipelineBlockCreate,
    PipelineBlockList,
    PipelineBlockStep,
    PipelineBlockView,
    PipelineDefinition,
)
from sqlalchemy import func, select

from ...errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from ..dojo.suites import DojoSuites
from .library import begin_library_write


def block_view(row: PipelineBlock) -> PipelineBlockView:
    return PipelineBlockView.model_validate(
        {key: getattr(row, key) for key in PipelineBlockView.model_fields}
    )


class PipelineBlocks:
    def __init__(self, session):
        self.session = session

    async def list(self) -> PipelineBlockList:
        rows = await self.session.scalars(
            select(PipelineBlock)
            .order_by(func.lower(PipelineBlock.name), PipelineBlock.id)
            .limit(MAX_BLOCKS)
        )
        return PipelineBlockList(items=[block_view(row) for row in rows])

    async def create(
        self, change: PipelineBlockCreate, caller: User | Agent
    ) -> PipelineBlockView:
        agent = isinstance(caller, Agent)
        if agent and change.study_id is None:
            # Members read a block by what it did; an agent's word is not enough.
            raise ValidationError(
                "A key saves a block with the Dojo study that tested it: run a "
                "design with these steps on a suite, then pass the study's id."
            )
        evidence = (
            await self._evidence(change.study_id, change.steps)
            if change.study_id
            else None
        )
        # The write lock makes the name and the count hold until the commit.
        await begin_library_write(self.session)
        require_block_steps(change.steps)
        if await self.session.scalar(
            select(PipelineBlock.id).where(PipelineBlock.name == change.name)
        ):
            raise ConflictError(
                f"A block named {change.name} already exists. Choose another name."
            )
        count = await self.session.scalar(
            select(func.count()).select_from(PipelineBlock)
        )
        if count >= MAX_BLOCKS:
            raise ConflictError(
                f"The library holds {MAX_BLOCKS} blocks. "
                "Delete one before saving another."
            )
        row = PipelineBlock(
            id=str(uuid4()),
            name=change.name,
            description=change.description,
            steps=[step.model_dump(mode="json") for step in change.steps],
            author=caller.name if agent else caller.email,
            author_kind="agent" if agent else "member",
            agent_id=caller.id if agent else None,
            study_id=change.study_id,
            evidence=evidence,
            created_at=datetime.now(UTC),
        )
        self.session.add(row)
        await self.session.commit()
        return block_view(row)

    async def _evidence(self, study_id: str, steps: Sequence[PipelineBlockStep]) -> str:
        """What a study found, once it is sure the study ran the steps."""
        try:
            study = await DojoSuites(self.session).get_study(study_id, calculate=True)
        except NotFoundError:
            raise ValidationError(f"There is no study {study_id}.") from None
        if not study.complete:
            raise ValidationError(
                "The study has not finished. Save the block once its runs are done."
            )
        if not ran_steps(PipelineDefinition.model_validate(study.definition), steps):
            raise ValidationError(
                "The study ran another design: none of its paths has these steps "
                "one after another with these settings."
            )
        if study.protocol is not None:
            return study.protocol.headline
        return f"Tested in study {study.name}."

    async def remove(self, identifier: str, caller: User | Agent) -> None:
        """Delete a block. Designs that copied its steps keep them. A key
        deletes only the blocks it saved."""
        await begin_library_write(self.session)
        row = await self.session.get(PipelineBlock, identifier)
        if row is None:
            raise NotFoundError("Block not found")
        if isinstance(caller, Agent) and not (
            row.author_kind == "agent" and row.agent_id == caller.id
        ):
            raise ForbiddenError("A key deletes only the blocks it saved")
        await self.session.delete(row)
        await self.session.commit()
