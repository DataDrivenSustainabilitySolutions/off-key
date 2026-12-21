"""Several Dojo datasets deleted in one request."""

from collections.abc import Awaitable, Callable
from typing import Literal

from off_key_core.db.models import Agent, User
from off_key_core.schemas.dojo import DeletionRefusal, DojoDeletion, DojoDeletionResult
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import DomainError
from .datasets import DojoDatasets

Kind = Literal["dataset"]


class DojoDeletions:
    """Delete datasets in one request, applying each dataset's own delete rules."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def remove(
        self, request: DojoDeletion, caller: User | Agent | None = None
    ) -> DojoDeletionResult:
        datasets = DojoDatasets(self.session)
        steps: list[tuple[Kind, str, Callable[[], Awaitable[None]]]] = [
            (
                "dataset",
                dataset_id,
                lambda dataset_id=dataset_id: datasets.remove(dataset_id, caller),
            )
            for dataset_id in dict.fromkeys(request.dataset_ids)
        ]
        deleted = 0
        refused: list[DeletionRefusal] = []
        for kind, item_id, delete in steps:
            try:
                await delete()
            except DomainError as error:
                await self.session.rollback()
                refused.append(
                    DeletionRefusal(kind=kind, id=item_id, reason=str(error))
                )
            else:
                deleted += 1
        return DojoDeletionResult(deleted=deleted, refused=refused)
