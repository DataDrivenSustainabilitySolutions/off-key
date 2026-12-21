"""Server-side library of saved `aberration.graph/1` component graphs."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from off_key_core.db.models import MonitoringPipeline
from off_key_core.schemas.components import (
    SavedGraphCreate,
    SavedGraphSummary,
    SavedGraphUpdate,
    SavedGraphView,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import NotFoundError, ValidationError

GRAPH_FORMAT = "aberration.graph/1"


def _now() -> datetime:
    return datetime.now(UTC)


def _validate_graph_document(graph: dict[str, Any]) -> None:
    if not isinstance(graph, dict) or graph.get("format") != GRAPH_FORMAT:
        raise ValidationError(f"Graph format must be {GRAPH_FORMAT!r}.")
    inputs = graph.get("inputs")
    nodes = graph.get("nodes")
    wires = graph.get("wires")
    if not isinstance(inputs, list):
        raise ValidationError("Graph must include an 'inputs' list.")
    if not isinstance(nodes, list):
        raise ValidationError("Graph must include a 'nodes' list.")
    if not isinstance(wires, list):
        raise ValidationError("Graph must include a 'wires' list.")


def _is_component_graph(row: MonitoringPipeline) -> bool:
    return (
        not row.archived
        and isinstance(row.draft, dict)
        and row.draft.get("format") == GRAPH_FORMAT
    )


def _summary(row: MonitoringPipeline) -> SavedGraphSummary:
    nodes = row.draft.get("nodes") if isinstance(row.draft, dict) else []
    return SavedGraphSummary(
        id=row.id,
        name=row.name,
        description=row.description,
        version=row.version,
        node_count=len(nodes) if isinstance(nodes, list) else 0,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _view(row: MonitoringPipeline) -> SavedGraphView:
    base = _summary(row)
    return SavedGraphView(
        **base.model_dump(),
        graph=dict(row.draft) if isinstance(row.draft, dict) else {},
        layout=dict(row.layout) if isinstance(row.layout, dict) else {},
    )


class SavedGraphLibrary:
    """CRUD for saved component graphs persisted in `monitoring_pipelines`."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_graphs(self) -> list[SavedGraphSummary]:
        rows = (
            (
                await self.session.execute(
                    select(MonitoringPipeline)
                    .where(MonitoringPipeline.archived.is_(False))
                    .order_by(
                        MonitoringPipeline.updated_at.desc(),
                        MonitoringPipeline.id.desc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        return [_summary(row) for row in rows if _is_component_graph(row)]

    async def get_graph(self, graph_id: str) -> SavedGraphView:
        row = await self.session.get(MonitoringPipeline, graph_id)
        if row is None or not _is_component_graph(row):
            raise NotFoundError(f"No saved graph {graph_id}")
        return _view(row)

    async def create_graph(self, body: SavedGraphCreate) -> SavedGraphView:
        _validate_graph_document(body.graph)
        now = _now()
        row = MonitoringPipeline(
            id=str(uuid4()),
            name=body.name.strip(),
            description=body.description.strip(),
            archived=False,
            is_template=True,
            version=1,
            draft=dict(body.graph),
            layout=dict(body.layout),
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        await self.session.flush()
        return _view(row)

    async def update_graph(
        self, graph_id: str, body: SavedGraphUpdate
    ) -> SavedGraphView:
        row = await self.session.get(MonitoringPipeline, graph_id)
        if row is None or not _is_component_graph(row):
            raise NotFoundError(f"No saved graph {graph_id}")
        if body.graph is not None:
            _validate_graph_document(body.graph)
            row.draft = dict(body.graph)
        if body.name is not None:
            row.name = body.name.strip()
        if body.description is not None:
            row.description = body.description.strip()
        if body.layout is not None:
            row.layout = dict(body.layout)
        row.version += 1
        row.updated_at = _now()
        await self.session.flush()
        return _view(row)

    async def delete_graph(self, graph_id: str) -> None:
        row = await self.session.get(MonitoringPipeline, graph_id)
        if row is None or not _is_component_graph(row):
            raise NotFoundError(f"No saved graph {graph_id}")
        await self.session.delete(row)
        await self.session.flush()
