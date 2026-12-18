"""Several Dojo items deleted in one request."""

from collections.abc import Awaitable, Callable
from typing import Literal

from off_key_core.db.models import Agent, User
from off_key_core.schemas.dojo import DeletionRefusal, DojoDeletion, DojoDeletionResult
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import DomainError
from .datasets import DojoDatasets
from .experiments import DojoExperiments

Kind = Literal["experiment", "dataset"]


class DojoDeletions:
    """Experiments, then datasets, each with the rules of its own delete."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def remove(
        self, request: DojoDeletion, caller: User | Agent | None = None
    ) -> DojoDeletionResult:
        experiments = DojoExperiments(self.session)
        datasets = DojoDatasets(self.session)
        steps: list[tuple[Kind, str, Callable[[], Awaitable[None]]]] = [
            *(
                ("experiment", id, lambda id=id: experiments.remove(id, caller))
                for id in dict.fromkeys(request.experiment_ids)
            ),
            *(
                ("dataset", id, lambda id=id: datasets.remove(id, caller))
                for id in dict.fromkeys(request.dataset_ids)
            ),
        ]
        deleted = 0
        refused: list[DeletionRefusal] = []
        for kind, id, delete in steps:
            try:
                await delete()
            except DomainError as error:
                await self.session.rollback()
                refused.append(DeletionRefusal(kind=kind, id=id, reason=str(error)))
            else:
                deleted += 1
        return DojoDeletionResult(deleted=deleted, refused=refused)
