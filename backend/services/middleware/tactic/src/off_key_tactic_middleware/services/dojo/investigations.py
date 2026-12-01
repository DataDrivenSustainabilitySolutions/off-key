"""Investigations: a question, the record of how it was answered, and a review.

An investigation holds what an experiment cannot: the question in words, the
protocol written before the evidence, what each experiment, study or run was
taken to show, windows of runs a person or an agent looked at and judged,
the conclusion (which may be a changed method, carried by a pipeline
proposal) and a member's verdict on it. Entries are only ever added, so the
record shows the order things happened in, dead ends included.

Anyone who may use the Dojo adds to the record, so one agent can check
another's work. Only who opened an investigation concludes it, and only a
member reviews it.
"""

from collections import Counter
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Agent,
    DojoExperiment,
    DojoInvestigation,
    DojoInvestigationEntry,
    DojoRun,
    DojoStudy,
    PipelineProposal,
    User,
)
from off_key_core.schemas.dojo import (
    MAX_INVESTIGATION_ENTRIES,
    EntryCreate,
    InvestigationCreate,
    InvestigationEntry,
    InvestigationListPage,
    InvestigationListQuery,
    InvestigationStatus,
    InvestigationSummary,
    InvestigationView,
)
from sqlalchemy import func, select

from ...domain import ConflictError, ForbiddenError, NotFoundError, ValidationError
from .experiments import metric_paths
from .owners import made_by

VERDICTS: dict[str, InvestigationStatus] = {
    "accept": "accepted",
    "question": "questioned",
    "reject": "rejected",
}
CITED = (
    ("experiment_id", DojoExperiment, "experiment"),
    ("study_id", DojoStudy, "study"),
    ("run_id", DojoRun, "run"),
    ("proposal_id", PipelineProposal, "pipeline proposal"),
)


def status_of(kinds: Sequence[tuple[str, str | None]]) -> InvestigationStatus:
    """The status a record shows: (kind, verdict) per entry, in order."""
    status: InvestigationStatus = "open"
    for kind, verdict in kinds:
        if kind == "conclusion":
            status = "concluded"
        elif kind == "review" and verdict is not None:
            status = VERDICTS[verdict]
    return status


def _author(caller: User | Agent) -> tuple[str, int | None, int | None]:
    if isinstance(caller, Agent):
        return caller.name, None, caller.id
    return caller.email, caller.id, None


class DojoInvestigations:
    def __init__(self, session):
        self.session = session

    async def create(
        self, request: InvestigationCreate, caller: User | Agent
    ) -> InvestigationView:
        await require_application_writes(self.session)
        agent = caller if isinstance(caller, Agent) else None
        row = DojoInvestigation(
            id=str(uuid4()),
            question=request.question.strip(),
            context=request.context.strip(),
            created_by=None if agent else caller.id,
            created_by_agent=agent.name if agent else None,
            created_by_agent_id=agent.id if agent else None,
        )
        self.session.add(row)
        await self.session.commit()
        return await self.get(row.id)

    async def list_investigations(
        self, query: InvestigationListQuery, caller: User | Agent | None = None
    ) -> InvestigationListPage:
        statement = select(DojoInvestigation)
        if query.mine and caller is not None:
            statement = statement.where(
                made_by(
                    caller,
                    DojoInvestigation.created_by,
                    DojoInvestigation.created_by_agent_id,
                )
            )
        rows = (
            await self.session.scalars(
                statement.order_by(
                    DojoInvestigation.created_at.desc(), DojoInvestigation.id
                )
            )
        ).all()
        by_investigation: dict[str, list[DojoInvestigationEntry]] = {
            row.id: [] for row in rows
        }
        if rows:
            for entry in (
                await self.session.scalars(
                    select(DojoInvestigationEntry)
                    .where(
                        DojoInvestigationEntry.investigation_id.in_(by_investigation)
                    )
                    .order_by(DojoInvestigationEntry.position)
                )
            ).all():
                by_investigation[entry.investigation_id].append(entry)
        summaries = [self._summary(row, by_investigation[row.id]) for row in rows]
        if query.status is not None:
            summaries = [item for item in summaries if item.status == query.status]
        page = summaries[query.offset : query.offset + query.limit]
        more = len(summaries) > query.offset + query.limit
        return InvestigationListPage(
            items=page, next_offset=query.offset + query.limit if more else None
        )

    async def get(self, investigation_id: str) -> InvestigationView:
        row = await self._investigation(investigation_id)
        entries = await self._entries(row.id)
        return InvestigationView(
            **self._summary(row, entries).model_dump(),
            context=row.context,
            record=await self._views(entries),
        )

    async def add_entry(
        self, investigation_id: str, entry: EntryCreate, caller: User | Agent
    ) -> InvestigationView:
        await require_application_writes(self.session)
        row = await self._investigation(investigation_id, lock=True)
        entries = await self._entries(row.id)
        if len(entries) >= MAX_INVESTIGATION_ENTRIES:
            raise ConflictError(
                f"An investigation holds at most {MAX_INVESTIGATION_ENTRIES} "
                "entries; open a new one that cites this one in its context"
            )
        self._require_allowed(row, entries, entry, caller)
        await self._require_cited(entry)
        author, member_id, agent_id = _author(caller)
        body = entry.model_dump(
            mode="json", exclude={"kind", "text"}, exclude_none=True
        )
        if not body.get("objectives"):
            body.pop("objectives", None)
        self.session.add(
            DojoInvestigationEntry(
                id=str(uuid4()),
                investigation_id=row.id,
                position=len(entries) + 1,
                kind=entry.kind,
                text=entry.text.strip(),
                body=body,
                author=author,
                created_by=member_id,
                created_by_agent_id=agent_id,
            )
        )
        await self.session.commit()
        return await self.get(row.id)

    async def remove(self, investigation_id: str, caller: User | Agent) -> None:
        """Delete an investigation; a key only its own, and none once reviewed."""
        await require_application_writes(self.session)
        row = await self._investigation(investigation_id)
        if isinstance(caller, Agent):
            if row.created_by_agent_id != caller.id:
                raise ForbiddenError("A key deletes only the investigations it made")
            reviewed = await self.session.scalar(
                select(func.count())
                .select_from(DojoInvestigationEntry)
                .where(
                    DojoInvestigationEntry.investigation_id == row.id,
                    DojoInvestigationEntry.kind == "review",
                )
            )
            if reviewed:
                raise ConflictError(
                    "A member reviewed this investigation, so it stays as the "
                    "record of that review"
                )
        await self.session.delete(row)
        await self.session.commit()

    # Helpers

    @staticmethod
    def _require_allowed(
        row: DojoInvestigation,
        entries: Sequence[DojoInvestigationEntry],
        entry: EntryCreate,
        caller: User | Agent,
    ) -> None:
        agent = isinstance(caller, Agent)
        if (
            entry.kind == "conclusion"
            and agent
            and row.created_by_agent_id != caller.id
        ):
            raise ForbiddenError(
                "Only who opened an investigation concludes it; add a note or a "
                "case instead"
            )
        if entry.kind == "review":
            if agent:
                raise ForbiddenError("Only a member reviews an investigation")
            if not any(item.kind == "conclusion" for item in entries):
                raise ConflictError("There is no conclusion to review yet")
        if entry.metric is not None or entry.objectives:
            known = set(metric_paths())
            for metric in [entry.metric or "", *entry.objectives]:
                name = metric.split(":")[0]
                if name and name not in known:
                    raise ValidationError(f"No metric {name!r}")

    async def _require_cited(self, entry: EntryCreate) -> None:
        for field, model, name in CITED:
            value = getattr(entry, field)
            if value is not None and await self.session.get(model, value) is None:
                raise NotFoundError(f"No {name} {value}")

    async def _entries(self, investigation_id: str) -> list[DojoInvestigationEntry]:
        return list(
            (
                await self.session.scalars(
                    select(DojoInvestigationEntry)
                    .where(DojoInvestigationEntry.investigation_id == investigation_id)
                    .order_by(DojoInvestigationEntry.position)
                )
            ).all()
        )

    async def _views(
        self, entries: Sequence[DojoInvestigationEntry]
    ) -> list[InvestigationEntry]:
        present: dict[str, set[str]] = {}
        for field, model, _ in CITED:
            wanted = {item.body[field] for item in entries if field in item.body}
            found = (
                (
                    await self.session.scalars(
                        select(model.id).where(model.id.in_(wanted))
                    )
                ).all()
                if wanted
                else []
            )
            present[field] = set(found)
        run_ids = present["run_id"]
        datasets = (
            dict(
                (
                    await self.session.execute(
                        select(DojoRun.id, DojoRun.dataset_id).where(
                            DojoRun.id.in_(run_ids)
                        )
                    )
                )
                .tuples()
                .all()
            )
            if run_ids
            else {}
        )
        views = []
        for item in entries:
            body: dict[str, Any] = item.body
            missing = any(
                field in body and body[field] not in present[field]
                for field, _, _ in CITED
            )
            views.append(
                InvestigationEntry.model_validate(
                    {
                        "id": item.id,
                        "position": item.position,
                        "kind": item.kind,
                        "text": item.text,
                        **body,
                        "dataset_id": datasets.get(body.get("run_id", "")),
                        "missing": missing,
                        "author": item.author,
                        "by_agent": item.created_by_agent_id is not None,
                        "created_at": item.created_at,
                    }
                )
            )
        return views

    @staticmethod
    def _summary(
        row: DojoInvestigation, entries: Sequence[DojoInvestigationEntry]
    ) -> InvestigationSummary:
        return InvestigationSummary(
            id=row.id,
            question=row.question,
            status=status_of(
                [(item.kind, item.body.get("verdict")) for item in entries]
            ),
            entries=dict(Counter(item.kind for item in entries)),
            created_by=row.created_by,
            created_by_agent=row.created_by_agent,
            created_at=row.created_at,
            updated_at=entries[-1].created_at if entries else row.created_at,
        )

    async def _investigation(
        self, investigation_id: str, *, lock: bool = False
    ) -> DojoInvestigation:
        row = await self.session.get(
            DojoInvestigation, investigation_id, with_for_update=lock
        )
        if row is None:
            raise NotFoundError("Investigation not found")
        return row
