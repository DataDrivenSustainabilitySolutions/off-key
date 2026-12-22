"""The component library as members, agents and the chat see it.

A component version is a draft an agent or a member wrote in Rust, its card
once built, the replays it was tested in and the promotions it went through.
Everything a component says about itself (its card, its outputs, the
compiler's messages about its source) is the component's own words: shown as
plain text, never followed.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from ..models.pipeline_digest import digest
from .conversations import Identifier
from .devices import FeatureAttribution
from .pipelines import BoundInput

Stage = Literal["draft", "tested", "reviewed", "live"]
Target = Literal["shadow", "live"]
Level = Literal["ask", "reviewer", "automatic"]
ComponentRole = Literal["transform", "model", "calibrator", "rule", "post-processing"]
ComponentName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{1,62}$")]
MAX_SOURCE = 200_000


class ComponentGraphExecutionConfig(BaseModel):
    """A pinned aberration.graph/1 document and its live reading bindings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    graph: dict[str, Any]
    bindings: list[BoundInput] = Field(min_length=1)
    # Ordered input_key list per graph input id (matches graph["inputs"] lanes).
    input_lanes: dict[str, list[str]] = Field(min_length=1)
    max_stale_ms: int | None = Field(default=None, ge=0, le=86_400_000)
    fuel: int = Field(default=10_000_000, ge=1_000, le=1_000_000_000)
    held_seconds: dict[str, float] = Field(default_factory=dict)
    # Optional overrides for local/test runs; defaults to COMPONENT_HOST / library dir.
    host_command: list[str] | None = None
    library_dir: str | None = None

    @model_validator(mode="after")
    def validate_graph_and_lanes(self) -> "ComponentGraphExecutionConfig":
        if self.graph.get("format") != "aberration.graph/1":
            raise ValueError("Component graph format must be 'aberration.graph/1'")
        bound_keys = {item.input_key for item in self.bindings}
        for input_id, keys in self.input_lanes.items():
            if not keys:
                raise ValueError(f"Graph input {input_id!r} must bind at least one key")
            missing = [key for key in keys if key not in bound_keys]
            if missing:
                raise ValueError(
                    f"Graph input {input_id!r} references unbound keys: {missing}"
                )
        return self

    @property
    def fingerprint(self) -> str:
        return digest(
            self.model_dump(
                mode="json",
                exclude={"host_command", "library_dir"},
            )
        )


class ComponentGraphMonitorCreate(BaseModel):
    """Start a live or shadow monitor running a pinned `aberration.graph/1` graph."""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=120, strict=True)
    graph: dict[str, Any] = Field(description="Pinned aberration.graph/1 document.")
    bindings: dict[str, list[str]] = Field(
        min_length=1,
        description="Ordered catalogue reading IDs for each graph input ID.",
    )
    max_stale_ms: int | None = Field(
        default=None,
        ge=0,
        le=86_400_000,
        description="Hold-last stale input limit in milliseconds.",
    )
    shadow: bool = Field(
        default=False,
        description=(
            "Shadow monitors learn and score without raising alarms and may run "
            "'tested' components."
        ),
    )
    fuel: int = Field(default=10_000_000, ge=1_000, le=1_000_000_000)


class ComponentGraphMonitorStarted(BaseModel):
    """Confirmation returned when a component-graph monitor is started."""

    monitor_id: str
    display_name: str
    reading_ids: list[str]
    shadow: bool
    stage: str
    pending_models: list[str] = Field(
        default_factory=list,
        description=(
            "Pretrained model checkpoints whose download was triggered or is still "
            "in progress on the model service."
        ),
    )


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ComponentDraft(_Body):
    name: ComponentName = Field(
        description=(
            "The component's name in the library, lowercase with dashes, such as "
            "slow-drift-rule. A new name starts at version 1."
        )
    )
    source: str = Field(
        min_length=1,
        max_length=MAX_SOURCE,
        description=(
            "The whole `src/lib.rs`: a type that implements `Component`, its card "
            "and `component!(Type);`, as in the template get_component_template gives."
        ),
    )
    parent_id: Identifier | None = Field(
        default=None,
        description=(
            "For a new version of an existing name: the id of its latest version."
        ),
    )
    conversation_id: Identifier | None = Field(
        default=None, description="The chat the draft came from."
    )


class VersionRef(BaseModel):
    id: str
    version: int
    stage: Stage
    created_at: datetime


class LibraryComponentSummary(BaseModel):
    id: str = Field(description="sha256 of the name and source: the version's id.")
    name: str
    version: int
    stage: Stage
    title: str | None = Field(description="The card's title, once built.")
    role: ComponentRole | None
    build_state: Literal["unbuilt", "built", "failed"]
    written_by: Literal["agent", "member"]
    author_name: str
    parent_id: str | None
    wasm_digest: str | None = Field(
        description="sha256 of the built .wasm, which a graph names."
    )
    created_at: datetime


class FiredAt(BaseModel):
    time: int = Field(description="Milliseconds since the epoch.")
    port: str
    reason: str
    strength: float | None
    attributions: list[FeatureAttribution] = Field(
        default_factory=list,
        description=(
            "Per-sensor attributions at this firing when produced by a "
            "multivariate model."
        ),
    )


class Fuel(BaseModel):
    median: int
    p99: int
    max: int
    budget: int = Field(description="The fuel one tick may burn.")
    series: list[tuple[int, int]] = Field(
        description="The most fuel a tick burned, per time bucket."
    )


class ReplaySummary(BaseModel):
    fired: list[FiredAt] = Field(description="The first events and alarms.")
    fired_count: int
    inputs: dict[str, list[tuple[int, float, float]]] = Field(
        description="Each input's lowest and highest value per time bucket."
    )
    outputs: dict[str, list[tuple[int, float, float]]] = Field(
        description="Each numeric output's lowest and highest value per bucket."
    )
    fuel: Fuel | None


class ReplayFailure(BaseModel):
    tick: int | None
    time: int | None
    reason: str


class ReplayCreate(_Body):
    reading_id: Identifier | None = Field(
        default=None, description="The reading the one input port replays."
    )
    bindings: dict[str, Identifier] | None = Field(
        default=None,
        max_length=16,
        description="Or: input port name to reading id, one per input port.",
    )
    days: int = Field(
        default=7, ge=1, le=14, description="How many days of recorded values."
    )
    settings: dict[str, Any] = Field(
        default_factory=dict,
        description="Settings by name; the card's defaults fill in.",
    )
    max_stale_ms: int | None = Field(
        default=None,
        ge=0,
        le=86_400_000,
        description=(
            "Hold each input port's latest fresh value across ticks until it is "
            "older than this many milliseconds; unset leaves missing cells empty."
        ),
    )


class ReplayView(BaseModel):
    id: str
    component_id: str
    bindings: dict[str, str]
    settings: dict[str, Any]
    start: datetime
    end: datetime
    ticks: int
    passed: bool = Field(description="Whether every tick ran without a failure.")
    failure: ReplayFailure | None
    summary: ReplaySummary
    seconds: float
    requested_by: str
    created_at: datetime


class ReplayRef(BaseModel):
    id: str
    ticks: int
    passed: bool
    fired_count: int
    created_at: datetime


class GraphReplayCreate(_Body):
    graph: dict[str, Any] = Field(
        description="Pinned aberration.graph/1 component graph definition."
    )
    bindings: dict[str, list[str]] | None = Field(
        default=None,
        max_length=32,
        description=(
            "Map each graph input id to reading id(s) (or Dojo series names/ids "
            "when dataset_id is set). Omit only when supplying readings_csv."
        ),
    )
    readings_csv: str | None = Field(
        default=None,
        max_length=2_000_000,
        description=(
            "Optional inline readings CSV (`time,<input>,...`) for replaying "
            "composer recordings on the server without catalogue bindings."
        ),
    )
    dataset_id: Identifier | None = Field(
        default=None,
        description=(
            "Optional Dojo dataset id to replay against instead of live telemetry "
            "history; enables fault-injected replay and label scoring."
        ),
    )
    days: int = Field(
        default=7,
        ge=1,
        le=14,
        description="Days of recorded telemetry to replay when dataset_id is omitted.",
    )
    max_stale_ms: int | None = Field(
        default=None,
        ge=0,
        le=86_400_000,
        description=(
            "Hold each input's latest fresh value across ticks until older than "
            "this many milliseconds."
        ),
    )
    include_recording: bool = Field(
        default=False,
        description=(
            "When true, include the full `aberration.recording/1` NDJSON recording "
            "so the composer can inspect every port across every tick."
        ),
    )


class GraphReplayLabels(BaseModel):
    total_labels: int
    caught: int
    missed: int
    false_firings: int
    detection_delays_seconds: list[float]
    precision: float | None
    recall: float | None


class GraphReplayView(BaseModel):
    ticks: int
    passed: bool = Field(description="Whether every tick ran without a failure.")
    failure: ReplayFailure | None
    fired_count: int
    fired_per_day: float | None
    fired: list[FiredAt] = Field(description="The first events and alarms.")
    dataset_id: str | None
    start: datetime
    end: datetime
    seconds: float
    label_evaluation: GraphReplayLabels | None = Field(
        default=None,
        description="Detection metrics against the Dojo dataset's visible labels.",
    )
    peak_attributions: list[FeatureAttribution] = Field(
        default_factory=list,
        description=(
            "Per-sensor attributions at the highest-scoring attributed tick "
            "of the replay."
        ),
    )
    recording: str | None = Field(
        default=None,
        description=(
            "Full `aberration.recording/1` NDJSON lines when `include_recording` "
            "was requested."
        ),
    )


class SavedGraphCreate(_Body):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    graph: dict[str, Any] = Field(
        description="Component graph document in aberration.graph/1 format."
    )
    layout: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional canvas node positions keyed by node or input id.",
    )


class SavedGraphUpdate(_Body):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    graph: dict[str, Any] | None = None
    layout: dict[str, Any] | None = None


class SavedGraphSummary(BaseModel):
    id: str
    name: str
    description: str
    version: int
    node_count: int
    created_at: datetime
    updated_at: datetime


class SavedGraphView(SavedGraphSummary):
    graph: dict[str, Any]
    layout: dict[str, Any]


class HostModelStatus(BaseModel):
    id: str
    family: str
    label: str
    task: Literal["forecast", "score_window"] = "forecast"
    device: Literal["cpu", "cuda"] = "cpu"
    multivariate: bool = False
    parameters: int | None = None
    download_bytes: int = 0
    status: Literal["not_downloaded", "downloading", "ready", "failed"]
    progress: float | None = None
    error: str | None = None


class HostBuiltinComponentView(BaseModel):
    component: str
    name: str
    version: str
    digest: str
    runtime: str
    card: dict[str, Any]


class HostModelsView(BaseModel):
    configured: bool
    available: bool
    error: str | None = None
    components: list[HostBuiltinComponentView]
    models: list[HostModelStatus]


class HostModelDownloadRequest(_Body):
    model: str = Field(min_length=1, max_length=200)


class ReviewRequest(_Body):
    target: Target = Field(
        description="`shadow` for monitors that alert nobody, `live` for those that do."
    )
    note: str | None = Field(
        default=None, max_length=2000, description="Why it is ready, for the reviewer."
    )


class ReviewDecision(_Body):
    decision: Literal["approve", "decline"]
    note: str | None = Field(default=None, max_length=2000)


class PromotionView(BaseModel):
    id: int
    component_id: str
    from_stage: Stage
    to_stage: Stage
    target: Target | None
    level: Literal["replay", "ask", "reviewer", "automatic"]
    state: Literal["waiting", "approved", "declined"]
    requested_by: str
    decided_by: str | None
    replay_id: str | None
    note: str | None
    stub: str | None = Field(
        default=None, description="What this step does not do yet, in plain words."
    )
    created_at: datetime
    decided_at: datetime | None


class LibraryComponentView(LibraryComponentSummary):
    source: str
    card: dict[str, Any] | None = Field(
        description="As the component describes itself: ports, settings and role."
    )
    build_log: str | None
    build_seconds: float | None
    conversation_id: str | None
    diff: str | None = Field(description="The source's diff to the version before.")
    versions: list[VersionRef] = Field(description="Every version of this name.")
    replays: list[ReplayRef] = Field(description="Newest first.")
    promotions: list[PromotionView] = Field(description="Oldest first.")
    reviewed_for: list[Target] = Field(
        description="The targets a review approved it for; `stage` is reviewed "
        "once one did."
    )


class BuildView(BaseModel):
    id: str
    build_state: Literal["built", "failed"]
    build_log: str | None = Field(
        description="The compiler's messages, or why the source was refused."
    )
    build_seconds: float | None
    card: dict[str, Any] | None
    wasm_digest: str | None


class ComponentTemplate(BaseModel):
    source: str = Field(description="A `src/lib.rs` to start a draft from.")
    wit: str = Field(description="The contract every component meets, in WIT.")
    guide: str = Field(description="How to write one, and the rules the host enforces.")


class PolicyRule(_Body):
    target: Target
    role: ComponentRole | None = Field(
        default=None, description="Any role if left out."
    )
    agent_id: int | None = Field(default=None, description="Any agent key if left out.")
    level: Level


class PolicyView(BaseModel):
    default: Level = Field(description="The level when no rule matches.")
    rules: list[PolicyRule]


class PolicyUpdate(_Body):
    rules: list[PolicyRule] = Field(max_length=200)
