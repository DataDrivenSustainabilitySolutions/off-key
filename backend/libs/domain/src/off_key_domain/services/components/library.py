"""The living library: write a draft, build it, replay it, ask for review.

A version is content-addressed and never changes once written; a change is a
new version. Agent keys see their own drafts and every version past draft;
members see everything. A passing replay on recorded readings moves a draft
to tested on its own, because the replay is the evidence. Whether a tested
version is reviewed is decided by the promotion policy, and every move is
recorded.
"""

import difflib
import json
import math
import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

from off_key_core.components import (
    graph_uses_remote_models,
    handle_host_call,
    is_host_builtin,
    lookup_host_builtin,
)
from off_key_core.config.components import get_component_settings
from off_key_core.db.dojo import DojoDataset, DojoLabel, DojoPoint, DojoSeries
from off_key_core.db.models import (
    Agent,
    ComponentPolicyRule,
    ComponentPromotion,
    ComponentReplay,
    DesignConversation,
    LibraryComponent,
    Telemetry,
    User,
)
from off_key_core.schemas.components import (
    BuildView,
    ComponentDraft,
    ComponentTemplate,
    GraphReplayCreate,
    GraphReplayView,
    LibraryComponentSummary,
    LibraryComponentView,
    PolicyRule,
    PolicyUpdate,
    PolicyView,
    PromotionView,
    ReplayCreate,
    ReplayRef,
    ReplayView,
    ReviewDecision,
    ReviewRequest,
    VersionRef,
)
from off_key_core.utils.forecast_client import inference_router
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import ConflictError, NotFoundError, ValidationError
from .monitors import (
    _graph_inputs,
    _required_graph_nodes,
    _validate_graph_inputs,
    ensure_remote_models,
    resolve_inference_urls,
)
from .replays import PORT_NAME, failure, readings_csv, summarize, summarize_graph
from .reviewer import ComponentReviewer, ComponentReviewRequest
from .sandbox import Sandbox, get_sandbox
from .source_check import problems

FUEL = 10_000_000
DEFAULT_LEVEL = "ask"
NUMERIC_INPUTS = {"value", "features", "score", "p-value"}
LISTED = 200
STUBS = {
    "reviewer": (
        "No reviewer agent runs yet. Until one does, a member decides this "
        "request as they would one that asks every time."
    ),
    "reviewed": (
        "Reviewed is as far as a component goes for now: a monitor cannot run "
        "library components until the graph host lands, so nothing reaches live."
    ),
}
GUIDE = """\
A component is one `src/lib.rs`: a type that implements `Component` (its \
state), `card()`, `init` and `step`, and ends with `component!(Type);`. \
`use aberration_guest::prelude::*;` brings in everything. Start from the \
template and keep its shape.

- card(): title, a description of what it does and when it gives nothing, \
role (Transform, Model, Calibrator, Rule, PostProcessing), category, \
`version: env!("CARGO_PKG_VERSION").into()`, input and output ports \
(PortType Value, Features, Score, PValue, Event, Alarm; Shape PerFeature or \
Joint), settings (Integer, Number, Boolean, Choice with min, max, default).
- init(&Settings): read settings with settings.integer("name"), .number, \
.boolean, .choice; they arrive checked against the card.
- step(&mut self, &Tick): input_number(tick, i)? is input i as Option<f64>, \
None when it has no value this tick. Return one Option<PortValue> per output \
port: PortValue::Number(x) for numbers, PortValue::Event(Event { reason, \
strength }) for an event. None means nothing this tick.
- Every number must be finite. A reading that is not finite arrives as None. \
There is no clock, file, network or randomness: tick.time is the only time.
- Each tick has a fuel budget of 10 million instructions and the instance \
16 MiB of memory.
- The server refuses sources that read other files or define macros: no \
include!, include_str!, macro_rules!, out-of-line `mod name;`, crate \
attributes `#![...]` or attributes beyond derive, cfg, test, allow, inline, \
repr and serde.
- Write a unit test under #[cfg(test)]; it is kept with the source.

Then build_component compiles it (about a second) and replay_component runs \
it on recorded values of a reading and reports where it fired and its fuel \
per tick. A replay that runs every tick moves the draft to tested; \
request_component_review hands it to the promotion policy."""


def _now() -> datetime:
    return datetime.now(UTC)


def version_string(version: int) -> str:
    """The version a draft's card carries: the library's number, as semver."""
    return f"0.{version}.0"


def content_id(name: str, source: str) -> str:
    """The id of a version: sha256 of its name and source, which holds its card."""
    canonical = json.dumps(
        {"name": name, "source": source}, sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + sha256(canonical.encode()).hexdigest()


def _author(caller: User | Agent) -> tuple[int | None, int | None, str]:
    if isinstance(caller, Agent):
        return caller.id, None, caller.name
    return None, caller.id, caller.email


def resolve_level(
    rules: list[ComponentPolicyRule],
    role: str | None,
    target: str,
    agent_id: int | None,
) -> str:
    """The level of the most specific rule that matches; an agent key counts
    more than a role. With no rule, a member is asked.

    The agent key is the one that wrote the version, not the one asking, and
    the role is the card's, which `cards` checks against its output ports.
    """
    best: tuple[int, str] | None = None
    for rule in rules:
        if rule.target != target:
            continue
        if rule.role is not None and rule.role != role:
            continue
        if rule.agent_id is not None and rule.agent_id != agent_id:
            continue
        score = (2 if rule.agent_id is not None else 0) + (1 if rule.role else 0)
        if best is None or score > best[0]:
            best = (score, rule.level)
    return best[1] if best else DEFAULT_LEVEL


def visible(caller: User | Agent, row: LibraryComponent) -> bool:
    """Members see every version; a key sees its own drafts and every version
    past draft."""
    if not isinstance(caller, Agent) or row.stage != "draft":
        return True
    return row.agent_id == caller.id


class ComponentLibrary:
    def __init__(
        self,
        session: AsyncSession,
        sandbox: Sandbox | None = None,
        reviewer: ComponentReviewer | None = None,
    ):
        self.session = session
        self.sandbox = sandbox or get_sandbox()
        self.reviewer = reviewer

    def template(self) -> ComponentTemplate:
        root = self.sandbox.settings.COMPONENTS_DIR
        path = root / "template" / "src" / "lib.rs" if root else None
        wit = self.sandbox.wit()
        if path is None or not path.is_file() or wit is None:
            raise NotFoundError("This server has no component template.")
        return ComponentTemplate(source=path.read_text(), wit=wit, guide=GUIDE)

    # Reading

    def _visible(self, caller: User | Agent, row: LibraryComponent) -> bool:
        return visible(caller, row)

    async def _row(self, caller: User | Agent, component_id: str) -> LibraryComponent:
        row = await self.session.get(LibraryComponent, component_id)
        if row is None or not self._visible(caller, row):
            raise NotFoundError(f"No component {component_id}")
        return row

    @staticmethod
    def _summary(row: LibraryComponent) -> dict[str, Any]:
        card = row.card if isinstance(row.card, dict) else {}
        return {
            "id": row.id,
            "name": row.name,
            "version": row.version,
            "stage": row.stage,
            "title": card.get("title"),
            "role": row.role,
            "build_state": row.build_state,
            "written_by": row.written_by,
            "author_name": row.author_name,
            "parent_id": row.parent_id,
            "wasm_digest": row.wasm_digest,
            "created_at": row.created_at,
        }

    async def listed(
        self, caller: User | Agent, name: str | None = None, stage: str | None = None
    ) -> list[LibraryComponentSummary]:
        """Newest first; an agent key sees only its own drafts."""
        query = select(LibraryComponent).order_by(
            LibraryComponent.created_at.desc(), LibraryComponent.id
        )
        if name is not None:
            query = query.where(LibraryComponent.name == name)
        if stage is not None:
            query = query.where(LibraryComponent.stage == stage)
        rows = await self.session.scalars(query.limit(LISTED * 2))
        return [
            LibraryComponentSummary.model_validate(self._summary(row))
            for row in rows
            if self._visible(caller, row)
        ][:LISTED]

    async def read(
        self, caller: User | Agent, component_id: str
    ) -> LibraryComponentView:
        row = await self._row(caller, component_id)
        versions = await self.session.scalars(
            select(LibraryComponent)
            .where(LibraryComponent.name == row.name)
            .order_by(LibraryComponent.version)
        )
        parent = (
            await self.session.get(LibraryComponent, row.parent_id)
            if row.parent_id
            else None
        )
        if parent is not None and not self._visible(caller, parent):
            parent = None
        replays = await self.session.scalars(
            select(ComponentReplay)
            .where(ComponentReplay.component_id == row.id)
            .order_by(ComponentReplay.created_at.desc())
            .limit(20)
        )
        promotions = list(
            await self.session.scalars(
                select(ComponentPromotion)
                .where(ComponentPromotion.component_id == row.id)
                .order_by(ComponentPromotion.id)
            )
        )
        return LibraryComponentView.model_validate(
            self._summary(row)
            | {
                "source": row.source,
                "card": row.card,
                "build_log": row.build_log,
                "build_seconds": row.build_seconds,
                "conversation_id": row.conversation_id,
                "diff": _diff(parent, row),
                "versions": [
                    VersionRef.model_validate(
                        {
                            "id": item.id,
                            "version": item.version,
                            "stage": item.stage,
                            "created_at": item.created_at,
                        }
                    )
                    for item in versions
                    if self._visible(caller, item)
                ],
                "replays": [
                    ReplayRef(
                        id=item.id,
                        ticks=item.ticks,
                        passed=item.passed,
                        fired_count=int(item.summary.get("fired_count", 0)),
                        created_at=item.created_at,
                    )
                    for item in replays
                ],
                "promotions": [_promotion(item) for item in promotions],
                "reviewed_for": sorted(
                    {
                        item.target
                        for item in promotions
                        if item.to_stage == "reviewed"
                        and item.state == "approved"
                        and item.target
                    }
                ),
            }
        )

    # Writing

    async def write(
        self, caller: User | Agent, draft: ComponentDraft
    ) -> tuple[LibraryComponentView, bool]:
        """Add a draft, or find the same one; whether it is new."""
        found = problems(draft.source)
        if found:
            raise ValidationError(
                "The source cannot be built: " + "; ".join(str(p) for p in found)
            )
        component_id = content_id(draft.name, draft.source)
        taken = ConflictError(
            f"The name {draft.name} is taken by another agent's draft; choose another."
        )
        existing = await self.session.get(LibraryComponent, component_id)
        if existing is not None:
            if not self._visible(caller, existing):
                raise taken
            return await self.read(caller, existing.id), False
        latest = await self.session.scalar(
            select(LibraryComponent)
            .where(LibraryComponent.name == draft.name)
            .order_by(LibraryComponent.version.desc())
            .limit(1)
            .with_for_update()
        )
        if latest is not None and not self._visible(caller, latest):
            raise taken
        if latest is not None and draft.parent_id != latest.id:
            raise ConflictError(
                f"{draft.name} already has version {latest.version} ({latest.id}). "
                "Pass it as parent_id to write the next version, or choose a new name."
            )
        if latest is None and draft.parent_id is not None:
            raise ValidationError(
                f"There is no {draft.name} yet, so it has no version to follow."
            )
        conversation = None
        if draft.conversation_id is not None:
            conversation = await self.session.get(
                DesignConversation, draft.conversation_id
            )
            if conversation is None or not _in_conversation(caller, conversation):
                raise ValidationError(f"No conversation {draft.conversation_id}")
        agent_id, member_id, name = _author(caller)
        row = LibraryComponent(
            id=component_id,
            name=draft.name,
            version=latest.version + 1 if latest else 1,
            parent_id=latest.id if latest else None,
            source=draft.source,
            agent_id=agent_id,
            member_id=member_id,
            written_by="agent" if agent_id is not None else "member",
            author_name=name,
            conversation_id=conversation.id if conversation else None,
            stage="draft",
            build_state="unbuilt",
            created_at=_now(),
        )
        try:
            async with self.session.begin_nested():
                self.session.add(row)
        except IntegrityError as error:
            raise ConflictError(
                f"Another version of {draft.name} was written at the same time. "
                "Read the library and write yours as the next version."
            ) from error
        return await self.read(caller, row.id), True

    async def build(self, caller: User | Agent, component_id: str) -> BuildView:
        """Compile a version in the sandbox; a built one is kept as it is."""
        row = await self._row(caller, component_id)
        if row.build_state != "built":
            # The build takes seconds; it holds no database connection meanwhile.
            await self.session.commit()
            built = await self.sandbox.build(row.source, version_string(row.version))
            row.build_state = "built" if built.ok else "failed"
            row.build_log = built.log or None
            row.build_seconds = round(built.seconds, 3)
            if built.ok and built.wasm is not None and built.card is not None:
                row.wasm = built.wasm
                row.wasm_digest = "sha256:" + sha256(built.wasm).hexdigest()
                row.card = built.card
                row.role = built.card.get("role")
            await self.session.flush()
        return BuildView.model_validate(
            {
                "id": row.id,
                "build_state": row.build_state,
                "build_log": row.build_log,
                "build_seconds": row.build_seconds,
                "card": row.card,
                "wasm_digest": row.wasm_digest,
            }
        )

    # Replaying

    async def _values(
        self, reading_id: str, start: datetime, end: datetime, limit: int
    ) -> list[tuple[int, float]]:
        rows = await self.session.execute(
            select(Telemetry.timestamp, Telemetry.value)
            .where(
                Telemetry.reading_id == reading_id,
                Telemetry.timestamp >= start,
                Telemetry.timestamp <= end,
                Telemetry.value.is_not(None),
            )
            .order_by(Telemetry.timestamp.desc())
            .limit(limit)
        )
        return [
            (int(timestamp.timestamp() * 1000), float(value))
            for timestamp, value in reversed(rows.all())
            if value is not None and math.isfinite(value)
        ]

    def _bindings(self, card: dict[str, Any], change: ReplayCreate) -> dict[str, str]:
        ports = [port for port in card.get("inputs") or () if isinstance(port, dict)]
        names = [str(port.get("name")) for port in ports]
        for port in ports:
            if not PORT_NAME.match(str(port.get("name"))):
                raise ValidationError(
                    f"Input port {str(port.get('name'))[:60]!r} needs a plain name: "
                    "lowercase letters, digits, - and _."
                )
            if port.get("type") not in NUMERIC_INPUTS:
                raise ValidationError(
                    f"Input {port.get('name')} takes {port.get('type')}, which no "
                    "reading gives; replay it inside a graph once the graph host lands."
                )
        if change.bindings is not None and change.reading_id is not None:
            raise ValidationError("Give reading_id or bindings, not both.")
        if change.bindings is None:
            if change.reading_id is None:
                raise ValidationError("Name the reading to replay with reading_id.")
            if len(names) != 1:
                raise ValidationError(
                    f"The component has {len(names)} inputs ({', '.join(names)}); "
                    "give bindings with a reading for each."
                )
            return {names[0]: change.reading_id}
        if sorted(change.bindings) != sorted(names):
            raise ValidationError(
                f"bindings must name exactly the inputs {', '.join(names)}."
            )
        return dict(change.bindings)

    async def replay(
        self, caller: User | Agent, component_id: str, change: ReplayCreate
    ) -> ReplayView:
        """Build if need be, then replay recorded readings through the version."""
        built = await self.build(caller, component_id)
        if built.build_state != "built":
            raise ValidationError(
                "The component does not build, so it cannot replay:\n"
                + (built.build_log or "")[:4000]
            )
        row = await self._row(caller, component_id)
        card = row.card or {}
        bindings = self._bindings(card, change)
        end = _now()
        start = end - timedelta(days=change.days)
        each = get_component_settings().COMPONENT_REPLAY_TICKS // len(bindings)
        columns: dict[str, list[tuple[int, float]]] = {}
        for port, reading in bindings.items():
            columns[port] = await self._values(reading, start, end, each)
            if not columns[port]:
                raise ValidationError(
                    f"{reading} has no recorded numbers in the last {change.days} days."
                )
        csv, times = readings_csv(
            list(bindings), columns, max_stale_ms=change.max_stale_ms
        )
        assert row.wasm is not None
        await self.session.commit()
        ran = await self.sandbox.replay(row.wasm, csv, change.settings, FUEL)
        failed = failure(ran.failure)
        passed = failed is None and len(ran.lines) == len(times) and bool(times)
        replay = ComponentReplay(
            id=str(uuid4()),
            component_id=row.id,
            bindings=bindings,
            settings=change.settings,
            start=datetime.fromtimestamp(times[0] / 1000, UTC) if times else start,
            end=datetime.fromtimestamp(times[-1] / 1000, UTC) if times else end,
            ticks=len(ran.lines),
            passed=passed,
            failure=failed,
            summary=summarize(card, columns, times, ran.lines, FUEL),
            seconds=round(ran.seconds, 3),
            requested_by=_author(caller)[2],
            created_at=_now(),
        )
        self.session.add(replay)
        await self.session.flush()
        if passed and row.stage == "draft":
            await self._promote(
                row,
                "tested",
                ComponentPromotion(
                    component_id=row.id,
                    from_stage="draft",
                    to_stage="tested",
                    level="replay",
                    state="approved",
                    requested_by=replay.requested_by,
                    decided_by="replay",
                    replay_id=replay.id,
                    note=f"Ran all {replay.ticks} ticks without a failure.",
                    created_at=_now(),
                    decided_at=_now(),
                ),
            )
        return _replay(replay)

    async def _promote(
        self, row: LibraryComponent, stage: str | None, promotion: ComponentPromotion
    ) -> ComponentPromotion | None:
        """Record a promotion and move the stage; None if a same one won a race."""
        try:
            async with self.session.begin_nested():
                self.session.add(promotion)
                if stage is not None:
                    row.stage = stage
        except IntegrityError:
            await self.session.refresh(row)
            return None
        return promotion

    async def replay_view(
        self, caller: User | Agent, component_id: str, replay_id: str
    ) -> ReplayView:
        row = await self._row(caller, component_id)
        replay = await self.session.get(ComponentReplay, replay_id)
        if replay is None or replay.component_id != row.id:
            raise NotFoundError(f"No replay {replay_id} of {component_id}")
        return _replay(replay)

    async def _resolve_graph_artifacts(
        self, caller: User | Agent, graph: dict[str, Any]
    ) -> dict[str, bytes]:
        needed = _required_graph_nodes(graph)
        fallback_dir = Path(os.environ.get("COMPONENT_LIBRARY_DIR", "components/dist"))
        artifacts: dict[str, bytes] = {}
        for name, digest in needed.items():
            if lookup_host_builtin(name) is not None:
                if is_host_builtin(name, digest):
                    continue
                raise ValidationError(
                    f"Host built-in component {name!r} digest mismatch: {digest}"
                )
            local = fallback_dir / f"{name}.wasm"
            if local.is_file():
                raw = local.read_bytes()
                if f"sha256:{sha256(raw).hexdigest()}" == digest:
                    artifacts[name] = raw
                    continue
            stmt = (
                select(LibraryComponent)
                .where(
                    LibraryComponent.name == name,
                    LibraryComponent.wasm_digest == digest,
                    LibraryComponent.build_state == "built",
                    LibraryComponent.wasm.is_not(None),
                )
                .limit(1)
            )
            row = (await self.session.execute(stmt)).scalar_one_or_none()
            if (
                row is None
                or row.wasm is None
                or (
                    isinstance(caller, Agent)
                    and row.stage == "draft"
                    and row.agent_id != caller.id
                )
            ):
                raise ValidationError(
                    f"Component {name!r} ({digest}) is not built or not visible to you."
                )
            artifacts[name] = row.wasm
        return artifacts

    async def _dataset_series_values(
        self, series_id: str, limit: int
    ) -> list[tuple[int, float]]:
        rows = await self.session.execute(
            select(DojoPoint.timestamp, DojoPoint.value)
            .where(DojoPoint.series_id == series_id)
            .order_by(DojoPoint.timestamp.desc())
            .limit(limit)
        )
        return [
            (int(timestamp.timestamp() * 1000), float(value))
            for timestamp, value in reversed(rows.all())
            if value is not None and math.isfinite(value)
        ]

    async def _load_dataset_columns(
        self,
        caller: User | Agent,
        dataset_id: str,
        column_specs: list[tuple[str, str]],
        each: int,
    ) -> tuple[dict[str, list[tuple[int, float]]], list[tuple[int, int]] | None]:
        dataset = await self.session.get(DojoDataset, dataset_id)
        if dataset is None:
            raise NotFoundError(f"No Dojo dataset {dataset_id}")
        series_rows = (
            (
                await self.session.execute(
                    select(DojoSeries).where(DojoSeries.dataset_id == dataset.id)
                )
            )
            .scalars()
            .all()
        )
        by_ref: dict[str, DojoSeries] = {}
        for series in series_rows:
            by_ref[series.id] = series
            by_ref[series.name] = series
            if series.reading_id:
                by_ref[series.reading_id] = series
        columns: dict[str, list[tuple[int, float]]] = {}
        for col_name, ref in column_specs:
            matched = by_ref.get(ref)
            if matched is None:
                raise ValidationError(
                    f"Dataset {dataset.id} has no series matching {ref!r}."
                )
            columns[col_name] = await self._dataset_series_values(matched.id, each)
            if not columns[col_name]:
                raise ValidationError(
                    f"Series {matched.name!r} in dataset {dataset.id} has no values."
                )
        source_meta = dataset.source if isinstance(dataset.source, dict) else {}
        if bool(source_meta.get("labels_hidden")) and isinstance(caller, Agent):
            return columns, None
        labels = (
            (
                await self.session.execute(
                    select(DojoLabel)
                    .where(DojoLabel.dataset_id == dataset.id)
                    .order_by(DojoLabel.start_at.asc())
                )
            )
            .scalars()
            .all()
        )
        intervals = [
            (
                int(label.start_at.timestamp() * 1000),
                int(label.end_at.timestamp() * 1000),
            )
            for label in labels
        ]
        return columns, intervals or None

    async def _load_history_columns(
        self,
        column_specs: list[tuple[str, str]],
        start: datetime,
        end: datetime,
        days: int,
        each: int,
    ) -> dict[str, list[tuple[int, float]]]:
        columns: dict[str, list[tuple[int, float]]] = {}
        for col_name, reading_id in column_specs:
            columns[col_name] = await self._values(reading_id, start, end, each)
            if not columns[col_name]:
                raise ValidationError(
                    f"{reading_id} has no recorded numbers in the last {days} days."
                )
        return columns

    @staticmethod
    def _parse_inline_readings_csv(
        raw_csv: str,
        expected_inputs: list[tuple[str, int]],
        max_ticks: int,
    ) -> tuple[str, list[int]]:
        expected_cols = [
            input_id if width == 1 else f"{input_id}[{idx}]"
            for input_id, width in expected_inputs
            for idx in range(width)
        ]
        lines = [line.strip() for line in raw_csv.splitlines() if line.strip()]
        if len(lines) < 2:
            raise ValidationError(
                "readings_csv must include a header row and at least one data row."
            )
        header = [cell.strip() for cell in lines[0].split(",")]
        expected_header = ["time", *expected_cols]
        if header != expected_header:
            raise ValidationError(
                "readings_csv header must match graph inputs exactly: expected "
                f"{','.join(expected_header)}"
            )
        data_rows = lines[1:]
        if len(data_rows) > max_ticks:
            raise ValidationError(
                f"readings_csv has {len(data_rows)} ticks; maximum is {max_ticks}."
            )
        times: list[int] = []
        for idx, row in enumerate(data_rows, start=2):
            parts = row.split(",")
            if len(parts) != len(expected_header):
                raise ValidationError(
                    f"readings_csv row {idx} has {len(parts)} columns, "
                    f"expected {len(expected_header)}."
                )
            try:
                times.append(int(parts[0]))
            except ValueError as exc:
                raise ValidationError(
                    f"readings_csv row {idx} has invalid integer millisecond time."
                ) from exc
        return "\n".join([",".join(expected_header), *data_rows]) + "\n", times

    async def replay_graph(
        self, caller: User | Agent, request: GraphReplayCreate
    ) -> GraphReplayView:
        """Replay a pinned `aberration.graph/1` on history, a dataset, or inline CSV."""
        max_ticks = get_component_settings().COMPONENT_REPLAY_TICKS
        end = _now()
        start = end - timedelta(days=request.days)
        label_intervals: list[tuple[int, int]] | None = None

        if request.readings_csv is not None:
            if request.dataset_id is not None:
                raise ValidationError(
                    "Pass either readings_csv or dataset_id, not both."
                )
            expected_inputs = _graph_inputs(request.graph)
            artifacts = await self._resolve_graph_artifacts(caller, request.graph)
            csv, times = self._parse_inline_readings_csv(
                request.readings_csv, expected_inputs, max_ticks
            )
        else:
            if not request.bindings:
                raise ValidationError(
                    "Provide reading bindings or inline readings_csv to replay."
                )
            expected_inputs = _validate_graph_inputs(request.graph, request.bindings)
            artifacts = await self._resolve_graph_artifacts(caller, request.graph)
            column_specs = [
                (input_id if width == 1 else f"{input_id}[{idx}]", ref)
                for input_id, width in expected_inputs
                for idx, ref in enumerate(request.bindings[input_id])
            ]
            each = max(max_ticks // max(len(column_specs), 1), 1)
            if request.dataset_id is not None:
                columns, label_intervals = await self._load_dataset_columns(
                    caller, request.dataset_id, column_specs, each
                )
            else:
                columns = await self._load_history_columns(
                    column_specs, start, end, request.days, each
                )
            csv, times = readings_csv(
                [col_name for col_name, _ in column_specs],
                columns,
                max_stale_ms=request.max_stale_ms,
            )

        host_call_handler = None
        if graph_uses_remote_models(request.graph):
            primary_url, gpu_url = resolve_inference_urls()
            if not primary_url and not gpu_url:
                raise ValidationError(
                    "This graph uses a host-backed model, but FORECAST_API_URL "
                    "(or GPU_INFERENCE_API_URL) is not configured."
                )
            await ensure_remote_models(
                request.graph, primary_url, gpu_url=gpu_url, fail_if_pending=True
            )
            client = inference_router(url=primary_url, gpu_url=gpu_url)
            host_call_handler = lambda msg: handle_host_call(  # noqa: E731
                msg, client, retryable_unavailable=False
            )
        await self.session.commit()
        ran = await self.sandbox.replay_graph(
            request.graph,
            artifacts,
            csv,
            FUEL,
            host_call_handler=host_call_handler,
        )
        summary = summarize_graph(
            ran.lines,
            labels=label_intervals,
            graph=request.graph,
            bindings=request.bindings,
        )
        failed = summary["stopped"] or failure(ran.failure)
        ticks = summary["ticks"]
        actual_start = datetime.fromtimestamp(times[0] / 1000, UTC) if times else start
        actual_end = datetime.fromtimestamp(times[-1] / 1000, UTC) if times else end
        span_days = max((actual_end - actual_start).total_seconds() / 86400.0, 0.0)
        recording_ndjson = (
            "\n".join(json.dumps(line, separators=(",", ":")) for line in ran.lines)
            if request.include_recording and ran.lines
            else None
        )
        return GraphReplayView.model_validate(
            {
                "ticks": ticks,
                "passed": failed is None and ticks == len(times) and bool(times),
                "failure": failed,
                "fired_count": summary["fired_count"],
                "fired_per_day": (
                    round(summary["fired_count"] / span_days, 3)
                    if span_days > 0
                    else None
                ),
                "fired": summary["fired"],
                "dataset_id": request.dataset_id,
                "start": actual_start,
                "end": actual_end,
                "seconds": round(ran.seconds, 3),
                "label_evaluation": summary["label_evaluation"],
                "peak_attributions": summary["peak_attributions"],
                "recording": recording_ndjson,
            }
        )

    # Promoting

    async def request_review(
        self, caller: User | Agent, component_id: str, request: ReviewRequest
    ) -> PromotionView:
        """Hand a tested version to the promotion policy for one target."""
        row = await self._row(caller, component_id)
        if row.stage == "draft":
            raise ValidationError(
                "Replay it first: a version is reviewed only after a replay on "
                "recorded readings ran every tick."
            )
        waiting = await self.session.scalar(
            select(ComponentPromotion).where(
                ComponentPromotion.component_id == row.id,
                ComponentPromotion.target == request.target,
                ComponentPromotion.state.in_(("waiting", "approved")),
                ComponentPromotion.to_stage == "reviewed",
            )
        )
        if waiting is not None:
            return _promotion(waiting)
        rules = list(await self.session.scalars(select(ComponentPolicyRule)))
        level = resolve_level(rules, row.role, request.target, row.agent_id)
        tested = await self.session.scalar(
            select(ComponentReplay)
            .where(ComponentReplay.component_id == row.id, ComponentReplay.passed)
            .order_by(ComponentReplay.created_at.desc())
            .limit(1)
        )
        state = "waiting"
        decided_by: str | None = None
        decided_at: datetime | None = None
        note = request.note
        if level == "automatic":
            state = "approved"
            decided_by = "policy: automatic"
            decided_at = _now()
        elif level == "reviewer" and self.reviewer is not None and tested is not None:
            outcome = await self._run_reviewer(caller, row, request.target, tested)
            if outcome.note:
                note = ((note + "\n\n") if note else "") + outcome.note
            if outcome.decision is not None:
                state = "approved" if outcome.decision == "approve" else "declined"
                decided_by = outcome.decided_by
                decided_at = _now()
        promotion = ComponentPromotion(
            component_id=row.id,
            from_stage=row.stage,
            to_stage="reviewed",
            target=request.target,
            level=level,
            state=state,
            requested_by=_author(caller)[2],
            decided_by=decided_by,
            replay_id=tested.id if tested is not None else None,
            note=note,
            created_at=_now(),
            decided_at=decided_at,
        )
        recorded = await self._promote(
            row,
            "reviewed" if state == "approved" and row.stage == "tested" else None,
            promotion,
        )
        if recorded is None:
            return await self.request_review(caller, component_id, request)
        return _promotion(recorded)

    async def _run_reviewer(
        self,
        caller: User | Agent,
        row: LibraryComponent,
        target: str,
        replay: ComponentReplay,
    ):
        assert self.reviewer is not None
        parent = (
            await self.session.get(LibraryComponent, row.parent_id)
            if row.parent_id
            else None
        )
        diff = (
            _diff(parent, row)
            if parent is not None and visible(caller, parent)
            else None
        )
        return await self.reviewer.review(
            ComponentReviewRequest(
                name=row.name,
                version=version_string(row.version),
                role=row.role,
                target=target,
                card=row.card or {},
                source=row.source,
                diff=diff,
                replay_ticks=replay.ticks,
                replay_summary=replay.summary or {},
            )
        )

    async def decide(
        self,
        member: User,
        component_id: str,
        promotion_id: int,
        decision: ReviewDecision,
    ) -> PromotionView:
        """A member approves or declines a waiting review."""
        row = await self._row(member, component_id)
        promotion = await self.session.get(ComponentPromotion, promotion_id)
        if promotion is None or promotion.component_id != row.id:
            raise NotFoundError(f"No review {promotion_id} of {component_id}")
        if promotion.state != "waiting":
            raise ConflictError(f"This review was already {promotion.state}.")
        if promotion.requested_by == _author(member)[2]:
            raise ValidationError(
                "You asked for this review, so another member decides it."
            )
        promotion.state = "approved" if decision.decision == "approve" else "declined"
        promotion.decided_by = _author(member)[2]
        promotion.decided_at = _now()
        if decision.note:
            promotion.note = (
                (promotion.note + "\n\n") if promotion.note else ""
            ) + decision.note
        if promotion.state == "approved" and row.stage == "tested":
            row.stage = "reviewed"
        await self.session.flush()
        return _promotion(promotion)

    async def policy(self) -> PolicyView:
        rules = await self.session.scalars(
            select(ComponentPolicyRule).order_by(ComponentPolicyRule.id)
        )
        return PolicyView(
            default=DEFAULT_LEVEL,
            rules=[
                PolicyRule.model_validate(
                    {
                        "target": rule.target,
                        "role": rule.role,
                        "agent_id": rule.agent_id,
                        "level": rule.level,
                    }
                )
                for rule in rules
            ],
        )

    async def set_policy(self, member: User, update: PolicyUpdate) -> PolicyView:
        """Replace every rule; the most specific match decides a request."""
        keys = [(rule.target, rule.role, rule.agent_id) for rule in update.rules]
        if len(set(keys)) != len(keys):
            raise ValidationError("Two rules name the same target, role and agent key.")
        agents = {rule.agent_id for rule in update.rules if rule.agent_id is not None}
        if agents:
            known = set(
                await self.session.scalars(select(Agent.id).where(Agent.id.in_(agents)))
            )
            if agents - known:
                raise ValidationError(
                    f"No agent key {sorted(agents - known)[0]}; list them under Agents."
                )
        await self.session.execute(delete(ComponentPolicyRule))
        name = _author(member)[2]
        for rule in update.rules:
            self.session.add(
                ComponentPolicyRule(
                    target=rule.target,
                    role=rule.role,
                    agent_id=rule.agent_id,
                    level=rule.level,
                    updated_by=name,
                    updated_at=_now(),
                )
            )
        await self.session.flush()
        return await self.policy()


def _in_conversation(caller: User | Agent, conversation: DesignConversation) -> bool:
    if isinstance(caller, Agent):
        return caller.hosted or conversation.agent_id == caller.id
    return conversation.member_id == caller.id


def _diff(parent: LibraryComponent | None, row: LibraryComponent) -> str | None:
    if parent is None:
        return None
    lines = difflib.unified_diff(
        parent.source.splitlines(keepends=True),
        row.source.splitlines(keepends=True),
        fromfile=f"{parent.name} {version_string(parent.version)}",
        tofile=f"{row.name} {version_string(row.version)}",
    )
    return "".join(lines)[:40_000]


def _promotion(item: ComponentPromotion) -> PromotionView:
    stub = None
    if item.level == "reviewer" and item.state == "waiting":
        stub = STUBS["reviewer"]
    elif item.to_stage == "reviewed" and item.state == "approved":
        stub = STUBS["reviewed"]
    return PromotionView.model_validate(
        {
            "id": item.id,
            "component_id": item.component_id,
            "from_stage": item.from_stage,
            "to_stage": item.to_stage,
            "target": item.target,
            "level": item.level,
            "state": item.state,
            "requested_by": item.requested_by,
            "decided_by": item.decided_by,
            "replay_id": item.replay_id,
            "note": item.note,
            "stub": stub,
            "created_at": item.created_at,
            "decided_at": item.decided_at,
        }
    )


def _replay(item: ComponentReplay) -> ReplayView:
    return ReplayView.model_validate(
        {
            "id": item.id,
            "component_id": item.component_id,
            "bindings": item.bindings,
            "settings": item.settings,
            "start": item.start,
            "end": item.end,
            "ticks": item.ticks,
            "passed": item.passed,
            "failure": item.failure,
            "summary": item.summary,
            "seconds": item.seconds,
            "requested_by": item.requested_by,
            "created_at": item.created_at,
        }
    )
