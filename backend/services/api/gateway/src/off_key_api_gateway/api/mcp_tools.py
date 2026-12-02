"""What an agent can do here, as MCP tools.

A tool is a name, what it is for, its arguments and one or two calls to the
gateway's own routes. It adds no rule of its own: the route decides what the
key may do and answers in the API's words, and a tool that reshapes an answer
does so only to spare the agent what it already holds.
"""

import inspect
import math
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from statistics import median
from types import FunctionType
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import uuid4

import anyio
import httpx2
from off_key_core.schemas.agents import AgentProfile
from off_key_core.schemas.pipeline_tools import (
    STEP_ID,
    ComponentSearchQuery,
    DesignEditOp,
)
from off_key_core.schemas.pipelines import MonitorRationale
from off_key_core.utils.timestamps import parse_utc_timestamp
from off_key_tactic_middleware.services.dojo.protocol import (
    GAP_FACTOR,
    RULE_REPEATS,
    RULE_SIGMAS,
)
from pydantic import BaseModel, ConfigDict, Field

INSTRUCTIONS = """\
You design anomaly monitors for the readings of this installation. A monitor \
runs a design: a graph of steps that leads from the input readings through \
preparation and a detector to calibration, a detection rule and the output.

A usual session:
0. get_access says what your key may do and whether a monitor has room to \
start now.
1. list_devices and list_readings show what can be monitored. profile_reading \
says what a reading looks like, which decides the steps it needs, and \
get_values shows its values over a time range. A reading \
belongs to one monitor at a time: list_readings names the monitor that \
holds a reading, and a design bound to it cannot start.
2. list_designs and get_design give a design to start from: a starter, a saved \
template or the design a running monitor uses.
3. search_components finds steps by purpose and get_component explains one \
with its settings. edit_design makes small changes and checks the result. Fix \
what its report lists before you go on.
4. test_design replays the design over recorded values of the readings, and \
get_test says how many alarms it would have raised, with the scores around \
the first ones. Compare variants on the same `dataset_id`, so they replay the \
same values; profile_series on it shows every series at once. To show that \
a design catches a specific problem the history lacks, pass `faults` to \
test_design: written into a copy, which get_test scores as caught or missed, \
with the delay. Without labels, `metrics.diagnostics` in get_test still \
judges the run: alarms right after gaps, scores that trend over time or \
follow an input's level, in `findings`.
Before you propose, test with the fault-injection protocol: create_suite with \
`faults_of` and `protocol` 'screening-v1' plants one fault per copy from a \
fixed grid (steps, slow drifts, gain errors, rising noise, spikes, freezes, \
gaps, impossible values) sized in the reading's own short-term noise, plus a \
clean copy. Pass the design's warm-up (`warmup_values`) and calibration \
window (`window_values`) in observations. Tune on `purpose` 'practice' \
suites with seeds of your choice; report on a 'test' suite, whose seed the \
server draws and whose fault places you do not see. run_study, then \
get_study gives `protocol`: the false-alarm budget on the clean copy first, \
then per fault family the size it catches from, chance-adjusted catches \
(an alarm that never stops scores 0) and what simple rules catch. A design \
over budget has no result. Missing a family is a fine result; say so. Rules \
alone are the baseline: a design worth proposing beats them somewhere, such \
as slow drifts, gain errors or rising noise, so try more than one detector \
family (forecaster, density, distance, rules) on the same suite before \
choosing, and compare them with get_study `compare_with`. Put the \
protocol's `headline` in your evidence.
To choose between candidates, put labelled datasets in a suite with \
create_suite, run_study each candidate over it, and get_study with \
`compare_with` pairs two complete ones. Their paired result is stronger \
evidence than one test.
5. propose_design hands the design to a member with your reason and the test. \
A member decides, and list_proposals shows the decision with their note. A key \
that may start monitors also has start_monitor. In shadow, a monitor records \
the alarms it would raise and alerts nobody.
6. list_monitors shows every monitor, with `mine` on those your key started, \
and get_monitor one with who started it and why. get_monitor_alarms lists \
the alarms it raised, or in shadow would have raised. Stop a shadow monitor of \
yours that is noisy or blind with stop_monitor, which frees its place, or \
propose it to run live with what it showed. Live monitors stay with members.
7. Clean up after yourself: list_my_tests shows the datasets and tests your \
key made, and delete_mine deletes those that have served, and your proposals \
once withdrawn or declined. Nothing else can be deleted with a key: not what \
members or other keys made, and no monitor, alarm or reading.

Each start carries a rationale for the members who read it next to the \
monitor: a summary, one plain line without numbers, then what it watches, why \
this design, the evidence and its limits, one or two sentences each with \
numbers. Leave the device out of the name. Note each fault you inject on its \
label: members read those notes as the faults caught or missed.

Warm-up: a design scores nothing until it has seen training_window_size plus \
calibration_window_size observations. These count observations, not time, so \
read the real cadence in profile_reading first: the starters assume a value \
every few seconds, and on a reading that reports every few minutes their \
windows outlast the recorded history. Shrink them to fit, or a test scores \
nothing.

A rule (a 0/1 flag from prepare.condition, scored by rule.score) alarms on \
policy.threshold: connect the detector straight to it, with no calibration \
step, and set value 1, so every 1 alarms from the first observation. A rule \
learns nothing, so the design has no warm-up. A design has one policy, so \
rules next to a learning detector share its calibration: use \
calibrate.fixed_split with policy.quantile at quantile 1.0, which keeps a \
lasting rule flag alarming. A rolling calibration such as \
calibrate.split, with policy.exceedance and several in a row, goes quiet on a \
fault that lasts. A rolling calibration needs a window that keeps a few \
scores above the boundary, about 2 / alpha or more: with fewer, one spike \
becomes the boundary for the whole window, so the design does not run.

Your own steps: when no component scores what the reading needs, write the \
score yourself from formula, rolling, accumulate and hold steps and end it in \
rule.score, which takes a feature as the score; calibrate it like any \
detector. list_blocks first: members and agents keep steps that worked as \
blocks, and edit_design's add_block copies one in. Explore an idea on the \
platform, not by downloading values: put the candidate feature into \
rule.score, run_study it on a practice protocol suite, and read each \
family's `separation` and the `clean_scores` in get_study. Separation tells \
whether the feature sets a fault apart at all, before any threshold; \
clean_scores, where a threshold would start raising false alarms. \
run_experiment varies the feature's settings across arms in one go. A step of \
yours that the protocol shows catching something is worth keeping: \
save_block with the study that tested it puts it in every member's palette \
with what that study found.

Pairing readings: an observation takes the latest value of every input, and \
a value is used for 3 of its reading's usual intervals and at least 30 s. A \
reading sent only when it changes, such as a setpoint or a state, goes quiet \
for hours while it holds, so get_test counts most observations as \
`stale_reading`. Name such inputs in the source step's `hold`, with how long \
their last value stays usable, so the design pairs the others with it.

A sensor that stops needs no step: a running monitor raises a `silence` \
alarm on its own once a bound reading stays quiet past its usual pauses, and \
get_monitor_alarms lists it. A test replays no silence alarm.

A warning that observations "are skipped" means nothing is scored for them, \
such as a division by 0. When that case is the incident (zero messages from a \
broker), score it: write the case with if, or add a rule branch for it.

Labelling: a label marks a known problem on a Dojo dataset as a time \
interval, and runs on the dataset are scored against the labels. Asked to \
label where some conditions hold, find the dataset and its series with \
get_dataset and pass the conditions to propose_labels. When they cannot be \
written as one condition, read get_dataset_values, work the intervals out and \
propose those, saying in `rule` how. A member adds or dismisses each; \
get_dataset shows which still wait.

Pass a design between tools as you received it: keep `definition` and `layout` \
together, and let edit_design make a change instead of rewriting them by hand.\
"""


class ApiRefusal(Exception):
    """A route answered with an error; ``detail`` is what it said."""

    def __init__(self, status: int, detail: str, retry_after: str | None = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.retry_after = retry_after


def _said(response: httpx2.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, list):
        # A refused request body: where each problem is and what it is.
        return "; ".join(
            f"{'.'.join(str(part) for part in item.get('loc', ())[1:])}: "
            f"{item.get('msg')}"
            for item in detail
        )
    return str(detail or response.text or response.reason_phrase)


def _answered(response: httpx2.Response) -> Any:
    """What a route answered, or its refusal."""
    if response.is_success:
        return response.json() if response.content else None
    raise ApiRefusal(
        response.status_code, _said(response), response.headers.get("retry-after")
    )


class Api:
    """The gateway's own routes, called as the caller of the MCP request,
    whose key ``agent`` describes."""

    def __init__(
        self,
        client: httpx2.AsyncClient,
        headers: dict[str, str],
        agent: AgentProfile,
    ):
        self._client = client
        self._headers = headers
        self.agent = agent

    @classmethod
    async def signed_in(
        cls, client: httpx2.AsyncClient, headers: dict[str, str]
    ) -> "Api":
        """The routes as the key the headers carry, once the API knows it."""
        agent = await client.get("/v1/agents/me", headers=headers)
        return cls(client, headers, AgentProfile.model_validate(_answered(agent)))

    async def get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        return _answered(
            await self._client.get(path, params=params, headers=self._headers)
        )

    async def post(self, path: str, body: Mapping[str, Any] | None = None) -> Any:
        return _answered(
            await self._client.post(path, json=body, headers=self._headers)
        )

    async def delete(self, path: str) -> Any:
        return _answered(await self._client.delete(path, headers=self._headers))


def _segment(value: str) -> str:
    if value in {"", ".", ".."} or "/" in value or "\\" in value:
        raise ApiRefusal(422, f"{value!r} is not an id")
    return quote(value, safe="")


class Args(BaseModel):
    """What a tool is called with. A name the tool does not know is refused."""

    model_config = ConfigDict(extra="forbid")


def _sent(args: BaseModel) -> dict[str, Any]:
    """The arguments the caller gave, as a route takes them. An argument that
    was left out stays out, so the route's own default holds, and null at the
    top stands for left out."""
    sent = args.model_dump(mode="json", exclude_unset=True)
    return {key: value for key, value in sent.items() if value is not None}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[BaseModel]
    call: Callable[[Api, Any], Awaitable[Any]]
    changes: bool
    starts: bool
    deletes: bool

    def schema(self) -> dict[str, Any]:
        return _without_titles(self.arguments.model_json_schema())


def _without_titles(schema: Any, names: bool = False) -> Any:
    """Pydantic titles every field after its name, which tells an agent nothing,
    and maps a tagged union's tags beside its `oneOf`, whose `const` tags
    already say the same.

    ``names`` says the keys are names of properties, not words of the schema.
    """
    if isinstance(schema, list):
        return [_without_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: _without_titles(value, not names and key in {"properties", "$defs"})
        for key, value in schema.items()
        if names or key not in {"title", "discriminator"}
    }


TOOLS: dict[str, Tool] = {}


def tool(
    arguments: type[BaseModel],
    *,
    changes: bool = False,
    starts: bool = False,
    deletes: bool = False,
):
    """Offer a function as a tool, named after it and described by its docstring.

    ``changes`` marks a tool that leaves something others see, ``starts`` one
    that only a key that may start monitors is offered, ``deletes`` one that
    removes for good what the key made.
    """

    def offer(call: FunctionType):
        described = " ".join((inspect.getdoc(call) or "").split())
        TOOLS[call.__name__] = Tool(
            call.__name__,
            described,
            arguments,
            call,
            changes or deletes,
            starts,
            deletes,
        )
        return call

    return offer


Design = dict[str, Any]
DESIGN = "The design, as get_design or edit_design returned its `definition`."
LAYOUT = "Its `layout` from the same answer, so that it opens well on the canvas."
BINDINGS = "The reading each input monitors: input slot id to reading id."


class Nothing(Args):
    pass


_MAY = {
    "nothing": (
        "propose: a member decides each design and starts it. start_monitor is "
        "not offered to this key."
    ),
    "shadow": (
        "propose, and start a monitor in shadow, where it records the alarms it "
        "would raise and alerts nobody."
    ),
    "live": "propose, and start a monitor in shadow or live.",
}


def _room(capacity: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not capacity:
        return None
    free = max(capacity["limit"] - capacity["running"], 0)
    return {**capacity, "free": free}


@tool(Nothing)
async def get_access(api: Api, args: Nothing):
    """What this key may do, how many monitors run against how many may, and
    how many proposals wait. Read it first: it says whether a design of yours
    can start now or only be proposed, and whether a member who accepts a
    proposal has room to start it."""
    waiting = await api.get("/v1/pipeline-proposals", {"status": "open"})
    room = _room(waiting.get("capacity"))
    if room is not None:
        running = await api.get("/v1/monitors", {"active": True})
        shadow = sum(1 for item in running if item.get("shadow"))
        room |= {"live": len(running) - shadow, "shadow": shadow}
    answer = {
        "key": api.agent.name,
        "starts": api.agent.starts.value,
        "may": _MAY[api.agent.starts],
        "monitors": room,
        "open_proposals": len(waiting.get("items", [])),
    }
    if room is not None and room["free"] == 0:
        answer["note"] = (
            f"All {room['limit']} monitor places are taken. Nothing starts until "
            "a member stops a monitor or raises the limit, unless a design "
            "replaces a running monitor: propose it with replace_monitor_id."
        )
    return answer


class Devices(Args):
    active: bool | None = Field(
        default=None,
        description="true keeps the devices that send data now, false the others.",
    )


@tool(Devices)
async def list_devices(api: Api, args: Devices):
    """The devices of the installation, each with the ids of its readings and
    whether it sends data now. Start here to find what can be monitored."""
    return await api.get("/v1/devices", _sent(args))


class Device(Args):
    device_id: str = Field(description="Id of a device, as list_devices gives it.")


async def _holders(api: Api) -> dict[str, dict[str, Any]]:
    """The running monitor that holds each reading, by reading id."""
    monitors = await api.get("/v1/monitors", {"active": True})
    return {
        reading: {"id": item["id"], "name": item.get("display_name")}
        for item in monitors
        for reading in item.get("reading_ids") or ()
    }


@tool(Device)
async def list_readings(api: Api, args: Device):
    """The readings of one device with their label, unit and kind of value,
    `interval_seconds` measured between its newest values, and `held_by` the
    running monitor that watches it. `interval_seconds` is null when too few
    values were recorded to measure it; `interval_unknown` then says why it
    was not measured instead. A design's inputs are bound to reading ids, and
    a reading belongs to one monitor at a time."""
    readings = await api.get(f"/v1/devices/{_segment(args.device_id)}/readings")
    held = await _holders(api)
    intervals: dict[str, float | None] = {}
    unknown: dict[str, str] = {}
    limit = anyio.Semaphore(8)

    async def measure(reading: str) -> None:
        async with limit:
            try:
                intervals[reading] = await _interval(api, reading)
            except ApiRefusal as refusal:
                unknown[reading] = (
                    f"Its values could not be read ({refusal.status}): "
                    f"{refusal.detail}. Ask again later, or use profile_reading."
                )

    async with anyio.create_task_group() as group:
        for item in readings[:CADENCE_READINGS]:
            if item.get("id"):
                group.start_soon(measure, item["id"])
    for item in readings[CADENCE_READINGS:]:
        unknown[item.get("id")] = (
            f"Not measured: only a device's first {CADENCE_READINGS} readings are."
            " Use profile_reading."
        )
    return [
        item
        | {
            "interval_seconds": intervals.get(item.get("id")),
            "held_by": held.get(item.get("id")),
        }
        | (
            {"interval_unknown": unknown[item.get("id")]}
            if item.get("id") in unknown
            else {}
        )
        for item in readings
    ]


# A device's readings measured at once, and the newest values each is read from.
CADENCE_READINGS = 100
CADENCE_VALUES = 50


async def _interval(api: Api, reading: str) -> float | None:
    """The usual time between a reading's newest values, as they were recorded,
    which can differ from what its recording policy says. None when too few
    values were recorded; a failed read is the route's refusal."""
    values = await api.get(
        f"/v1/readings/{_segment(reading)}/measurements", {"limit": CADENCE_VALUES}
    )
    if not isinstance(values, list):
        return None
    times = sorted(
        parse_utc_timestamp(item["timestamp"])
        for item in values
        if isinstance(item, dict) and item.get("timestamp")
    )
    gaps = [(later - earlier).total_seconds() for earlier, later in pairwise(times)]
    gaps = [gap for gap in gaps if gap > 0]
    return round(median(gaps), 3) if gaps else None


class Profile(Args):
    reading_id: str
    days: int = Field(default=14, ge=1, le=90, description="How far back to look.")


@tool(Profile)
async def profile_reading(api: Api, args: Profile):
    """What a reading looked like over the last days: how often it reports and
    where it has gaps, how far its values reach, how much of its variation
    follows the hour of the day or the day of the week, how far its level
    moved, and how it relates to its own past: autocorrelation, suggested lags
    and cycles. Read it before you choose steps, and before you set how many
    observations a design learns from."""
    return await api.get(
        f"/v1/readings/{_segment(args.reading_id)}/profile", {"days": args.days}
    )


@tool(ComponentSearchQuery)
async def search_components(api: Api, args: ComponentSearchQuery):
    """Find steps by what they should do, a few lines each, the best fit first.
    Use it whenever a design needs a step you cannot name: a way to calm noise,
    to follow a daily rhythm, to combine readings, another detector."""
    return await api.get("/v1/pipeline-components/search", _sent(args))


class Component(Args):
    component_id: str = Field(
        description="Id of a component, as search_components gives it."
    )


@tool(Component)
async def get_component(api: Api, args: Component):
    """One step in full: what it does, when to use it, and every setting with
    its help, bounds and default. Read it before you add the step or change
    its settings."""
    return await api.get(f"/v1/pipeline-components/{_segment(args.component_id)}")


@tool(Nothing)
async def list_designs(api: Api, args: Nothing):
    """The designs to start from: the built-in starters, the templates members
    saved, and the monitors with the readings each watches. Read one with
    get_design."""
    catalog = await api.get("/v1/pipeline-components")
    saved = await api.get("/v1/pipelines", {"limit": 100})
    monitors = await api.get("/v1/monitors")
    return {
        "starters": [
            {"id": item["id"], "name": item["name"]} for item in catalog["templates"]
        ],
        "templates": [
            {key: item[key] for key in ("id", "name", "description")}
            for item in saved["items"]
        ],
        "monitors": [
            {
                key: item.get(key)
                for key in ("id", "display_name", "reading_ids", "active", "shadow")
            }
            | {"started_by": _started_by(item)}
            for item in monitors
        ],
    }


class DesignRef(Args):
    source: Literal["starter", "template", "monitor", "proposal"] = Field(
        description="Where the design is, as list_designs or list_proposals names it."
    )
    id: str


@tool(DesignRef)
async def get_design(api: Api, args: DesignRef):
    """One design with its `definition` and `layout`, and for a monitor or a
    proposal the `bindings` of its inputs to readings. Change it with
    edit_design."""
    key = _segment(args.id)
    if args.source == "starter":
        catalog = await api.get("/v1/pipeline-components")
        found = next((t for t in catalog["templates"] if t["id"] == args.id), None)
        if found is None:
            raise ApiRefusal(404, f"No starter is called {args.id!r}")
        return found
    if args.source == "template":
        saved = await api.get(f"/v1/pipelines/{key}")
        return {
            "name": saved["name"],
            "description": saved["description"],
            "definition": saved["draft"],
            "layout": saved["layout"],
        }
    if args.source == "proposal":
        return await api.get(f"/v1/pipeline-proposals/{key}")
    running = await api.get(f"/v1/monitors/{key}/pipeline")
    bound = ((running.get("run") or {}).get("binding_metadata") or {}).get("readings")
    return {
        "definition": running["definition"],
        "layout": running["layout"],
        "bindings": {item["slot_id"]: item["reading_id"] for item in bound or ()},
    }


class AddBlock(Args):
    """Copy a saved block's steps in, from `after` to `before`: before a
    step with one input it goes in front; before a calibration it scores
    beside the detectors."""

    op: Literal["add_block"]
    block_id: str
    id: str | None = Field(
        default=None,
        pattern=STEP_ID,
        max_length=90,
        description="Its steps become id_1, id_2, ...",
    )
    after: str | None = None
    before: str | None = None


EditOrBlock = Annotated[
    DesignEditOp | AddBlock,
    Field(discriminator="op"),
]


class Edit(Args):
    definition: Design | None = Field(
        default=None, description=DESIGN + " Left out, the design starts empty."
    )
    layout: Design | None = Field(default=None, description=LAYOUT)
    edits: list[EditOrBlock] = Field(
        min_length=1, max_length=100, description="The changes to make, in order."
    )


async def _block_edits(api: Api, edits: list[Any]) -> list[dict[str, Any]]:
    """The edits with each block spelled out as the steps it copies in."""
    blocks: dict[str, Any] | None = None
    sent: list[dict[str, Any]] = []
    for edit in edits:
        if not isinstance(edit, AddBlock):
            sent.append(edit.model_dump(mode="json", exclude_unset=True))
            continue
        if blocks is None:
            listed = await api.get("/v1/pipeline-blocks")
            blocks = {item["id"]: item for item in listed["items"]}
        block = blocks.get(edit.block_id)
        if block is None:
            raise ApiRefusal(422, f"There is no block {edit.block_id}; list_blocks")
        prefix = edit.id or "block"
        names = [f"{prefix}_{index}" for index in range(1, len(block["steps"]) + 1)]
        for index, (name, step) in enumerate(zip(names, block["steps"], strict=True)):
            sent.append(
                {
                    "op": "add_step",
                    "component": step["component"],
                    "id": name,
                    "params": step["params"],
                    **({"label": step["label"]} if step.get("label") else {}),
                    **({"after": names[index - 1]} if index else {}),
                }
            )
        if edit.after is not None:
            sent.append({"op": "connect", "source": edit.after, "target": names[0]})
        if edit.before is not None:
            sent.append({"op": "connect", "source": names[-1], "target": edit.before})
    return sent


@tool(Edit)
async def edit_design(api: Api, args: Edit):
    """Change a design in small edits and check the result. Either every edit
    is made or none, and nothing is saved: the answer holds the changed
    `definition` and `layout`, the ids the edits `added`, and a `report` with
    the issues left. A design that would not run is no error, so read
    `report.issues` and fix them with further edits. `add_block` copies in a
    saved block from list_blocks."""
    body = _sent(args)
    body["edits"] = await _block_edits(api, args.edits)
    answer = await api.post("/v1/pipelines/edit", body)
    nodes = (answer.get("definition") or {}).get("nodes") or []
    answer["report"] = _compact(answer.get("report") or {}, nodes)
    if not any(node.get("kind") == "detector" for node in nodes):
        answer["note"] = STARTER_NOTE
    return answer


STARTER_NOTE = (
    "The design has no detector yet. A starter is quicker than building one: "
    "list_designs lists them and get_design with source 'starter' gives one."
)
# A step after the detector works on scores, so its features say nothing new.
SCORED = {"calibration", "policy", "output"}
# What a report says that an agent needs only where it differs.
QUIET = {
    "selected_node_id": None,
    "features_complete": True,
    "provenance_complete": True,
    "issues_truncated": False,
    "preparation_observations": 0,
    "ready_after": {},
}


def _compact(report: dict[str, Any], nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """The report without what the agent holds or what says nothing: the design
    it came with, the fingerprint, defaults, and features after the detector."""
    scored = {node.get("id") for node in nodes if node.get("kind") in SCORED}
    compact = {
        key: value
        for key, value in report.items()
        if key not in {"definition", "definition_omitted", "fingerprint"}
        and (key not in QUIET or value != QUIET[key])
    }
    if "features" in compact:
        compact["features"] = {
            step: [
                {key: value for key, value in item.items() if value not in (None, [])}
                for item in columns
            ]
            for step, columns in compact["features"].items()
            if step not in scored
        }
    return compact


class Check(Args):
    definition: Design = Field(description=DESIGN)


@tool(Check)
async def validate_design(api: Api, args: Check):
    """Check a design you hold without changing it: whether it would run, the
    issues if not, and the features at every step. edit_design already checks
    what it returns, so use this for a design that came from elsewhere."""
    report = await api.post("/v1/pipelines/validate", _sent(args))
    return _compact(report, args.definition.get("nodes") or [])


class InjectedFault(Args):
    kind: Literal[
        "step", "drift", "gain", "noise", "spike", "freeze", "gap", "out_of_range"
    ]
    reading: str
    also: list[str] = Field(
        default_factory=list, description="Readings with the same fault at once."
    )
    start: datetime
    end: datetime
    size: float | None = Field(default=None, description="In the reading's unit.")
    sigmas: float | None = Field(
        default=None, description="Or: in short-term noise; default 3."
    )
    onset_seconds: float | None = Field(default=None, ge=0)
    recovery: Literal["sudden", "gradual", "none"] = "sudden"
    recovery_seconds: float | None = Field(default=None, gt=0)
    noise_factor: float | None = Field(default=None, gt=1)
    value: float | None = Field(default=None, description="Freeze, out_of_range.")


class Test(Args):
    definition: Design = Field(description=DESIGN)
    bindings: dict[str, str] = Field(
        min_length=1,
        description=BINDINGS + " With `dataset_id`, a series name works too.",
    )
    days: int = Field(
        default=7,
        ge=1,
        le=30,
        description="How many days of recorded values to replay, up to now.",
    )
    dataset_id: str | None = Field(
        default=None,
        description=(
            "A Dojo dataset to replay, such as an earlier test's, so results "
            "compare. `days` is then not used."
        ),
    )
    name: str = Field(
        default="Test by an agent",
        min_length=1,
        max_length=100,
        description="Its name in the Dojo, where members see it.",
    )
    faults: list[InjectedFault] = Field(
        default_factory=list,
        max_length=20,
        description=("Written into a labelled copy after warm-up, not overlapping."),
    )


@tool(Test, changes=True)
async def test_design(api: Api, args: Test):
    """Replay a design over recorded values of its readings, as a monitor would
    have seen them, in the Dojo; follow it with get_test. `notes` say how much
    of the replay the warm-up takes and whether a running monitor holds a bound
    reading. Test before you propose or start, and test a changed design on
    the same `dataset_id`, which with `faults` is the copy holding them."""
    if args.dataset_id:
        dataset = await api.get(f"/v1/dojo/datasets/{_segment(args.dataset_id)}")
    else:
        now = datetime.now(UTC)
        dataset = await api.post(
            "/v1/dojo/datasets/history",
            {
                "name": f"{args.name} · last {args.days} days",
                "reading_ids": sorted(set(args.bindings.values())),
                "start": (now - timedelta(days=args.days)).isoformat(),
                "end": now.isoformat(),
            },
        )
    series = _bound(dataset)
    missing = sorted(set(args.bindings.values()) - series.keys())
    if missing:
        raise ApiRefusal(422, f"The dataset holds no values of {', '.join(missing)}")
    if args.faults:
        dataset = await _with_faults(api, dataset, series, args)
        series = _bound(dataset)
    run = await api.post(
        "/v1/dojo/runs",
        {
            "dataset_id": dataset["id"],
            "name": args.name,
            "definition": args.definition,
            "bindings": {
                slot: series[reading] for slot, reading in args.bindings.items()
            },
        },
    )
    answer = {
        "run_id": run["id"],
        "dataset_id": dataset["id"],
        "status": run["status"],
        "points_total": run["points_total"],
        "start_at": dataset["start_at"],
        "end_at": dataset["end_at"],
    }
    notes = [
        _warm_up(args.definition, dataset, run["points_total"], len(args.bindings))
    ]
    try:
        held = await _holders(api)
    except ApiRefusal:
        held = {}
    taken = sorted(
        f"{reading} (monitor {held[reading]['id']})"
        for reading in set(args.bindings.values())
        if reading in held
    )
    if taken:
        notes.append(
            "A running monitor already holds "
            + ", ".join(taken)
            + ", so this design cannot start on it. Test it all the same, then "
            "bind other readings or propose it to replace that monitor."
        )
    if notes := [note for note in notes if note]:
        answer["notes"] = notes
    return answer


def _bound(dataset: Mapping[str, Any]) -> dict[str, str]:
    """A dataset's series by the reading they were copied from and by name, so
    a test binds an uploaded or benchmark series too."""
    named = {item["name"]: item["id"] for item in dataset["series"]}
    return named | {
        item["reading_id"]: item["id"]
        for item in dataset["series"]
        if item.get("reading_id")
    }


async def _with_faults(api: Api, dataset: dict, series: dict, args: Test) -> dict:
    """A copy of the dataset with the faults written in and labelled."""
    named = {name for item in args.faults for name in (item.reading, *item.also)}
    unknown = sorted(named - series.keys())
    if unknown:
        raise ApiRefusal(
            422, f"Faults name readings the test does not bind: {', '.join(unknown)}"
        )
    return await api.post(
        f"/v1/dojo/datasets/{_segment(dataset['id'])}/faults",
        {
            "name": f"{args.name} · {len(args.faults)} injected "
            + ("fault" if len(args.faults) == 1 else "faults"),
            "faults": [_fault(item, series) for item in args.faults],
        },
    )


def _fault(item: InjectedFault, series: dict) -> dict[str, Any]:
    shape = item.model_dump(
        exclude={"reading", "also", "start", "end"}, exclude_defaults=True
    )
    return {
        **shape,
        "series_id": series[item.reading],
        "with_series": [series[name] for name in item.also],
        "start_at": item.start.isoformat(),
        "end_at": item.end.isoformat(),
    }


def _hidden(dataset: Mapping[str, Any]) -> bool:
    """A test suite's copy: where its faults lie is kept from keys."""
    plan = (dataset.get("source") or {}).get("protocol") or {}
    return plan.get("purpose") == "test"


WARM_UP_WINDOWS = ("training_window_size", "calibration_window_size")


def _windows(settings: Mapping[str, Any], keys: tuple[str, ...]) -> int:
    """The observations the named windows of a design's settings take."""
    return sum(settings.get(key) or 0 for key in keys)


def _warm_up(definition: Design, dataset: dict, points: int, inputs: int) -> str:
    """How much of a replay the warm-up takes, said before the test runs."""
    settings = definition.get("settings") or {}
    detectors = [
        node.get("component")
        for node in definition.get("nodes") or []
        if node.get("kind") == "detector"
    ]
    # Rules learn nothing, so a design of rules alone only calibrates, and
    # on a fixed threshold, with no calibration step, it does not warm up.
    rules_only = bool(detectors) and all(item == "rule.score" for item in detectors)
    calibrates = any(
        node.get("kind") == "calibration" for node in definition.get("nodes") or []
    )
    if rules_only and not calibrates:
        return (
            "No warm-up: rules on a fixed threshold score from the first "
            "observation, whatever training_window_size and "
            "calibration_window_size say."
        )
    windows = ("calibration_window_size",) if rules_only else WARM_UP_WINDOWS
    warm_up = _windows(settings, windows)
    observations = points // max(inputs, 1)
    if not warm_up or not observations:
        return ""
    if warm_up >= observations:
        return (
            f"The replay holds about {observations} observations, fewer than "
            f"the warm-up of {warm_up}, so nothing will be scored. Test more "
            "days or shrink training_window_size and calibration_window_size."
        )
    try:
        start = datetime.fromisoformat(dataset["start_at"])
        end = datetime.fromisoformat(dataset["end_at"])
    except (KeyError, TypeError, ValueError):
        return ""
    share = warm_up / observations
    scored_from = (start + (end - start) * share).isoformat()
    return (
        f"Warm-up takes {warm_up} of about {observations} observations "
        f"({share:.0%}), so scoring starts near {scored_from}."
    )


async def _settled(read: Callable[[], Awaitable[dict]], done, wait: int) -> dict:
    """Read until ``done`` says so or the wait is over, so an agent asks seldom."""
    last = anyio.current_time() + wait - PAUSE
    # What is read lives in another service, which offers no event to wait on.
    while not done(state := await read()) and anyio.current_time() <= last:  # noqa: ASYNC110
        await anyio.sleep(PAUSE)
    return state


PAUSE = 3.0
WAIT = Field(
    default=20,
    ge=0,
    le=45,
    description="How many seconds to wait for it to finish before answering.",
)


class TestRef(Args):
    run_id: str = Field(description="The `run_id` test_design answered with.")
    wait_seconds: int = WAIT


@tool(TestRef)
async def get_test(api: Api, args: TestRef):
    """How a test stands and, once it has `succeeded`, what it found: how many
    results alarmed, how many separate alarms per day, and against the
    dataset's labels (injected faults among them) how many it caught and how
    late, false alarms listed first. `alarms.excerpts` holds the score and
    threshold around the first alarms; read the input values then with
    get_values. `stats` says why
    observations gave no result. Call it again while `queued` or `running`."""
    path = f"/v1/dojo/runs/{_segment(args.run_id)}"
    run = await _settled(
        lambda: api.get(path),
        _run_ended,
        args.wait_seconds,
    )
    # The agent holds the design; the compiled copy of it is long.
    answer = _results_are(_renamed(run, {"id": "run_id", "alarm_count": ALARMING}))
    del answer["definition"]
    # A key is no member: the run names the agent instead.
    if agent := answer.pop("created_by_agent", None):
        answer["created_by"] = f"Agent · {agent}"
    if meanings := {
        key: STATS[key] for key in answer.get("stats") or {} if key in STATS
    }:
        answer["stats_meaning"] = meanings
    if run["status"] == "succeeded":
        metrics = await api.get(f"{path}/metrics")
        hidden = _hidden(
            await api.get(f"/v1/dojo/datasets/{_segment(run['dataset_id'])}")
        )
        if hidden:
            metrics = {**metrics, "labels": []}
            answer["note_on_labels"] = (
                "This copy belongs to a test suite: where its faults lie is "
                "kept from keys, so its labels and which alarms were false "
                "are left out. get_study reports the suite as a whole."
            )
        metrics = answer["metrics"] = _results_are(
            _renamed(metrics, {"alarm_count": ALARMING})
        )
        answer["alarms"] = {"count": 0, "listed": [], "complete": True}
        if metrics.get("scored_from") is None:
            answer["note"] = _unscored(run)
        elif run.get("alarm_count"):
            with suppress(ApiRefusal):
                alarmed = await _alarmed(api, path)
                answer["alarms"], around = _episodes(*alarmed, metrics)
                with suppress(ApiRefusal):
                    answer["alarms"]["excerpts"] = {
                        "columns": ["time", "score", "threshold", "alarm"],
                        "around": [
                            {
                                "start": item["start"],
                                "rows": await _excerpt(api, path, item),
                            }
                            for item in around
                        ],
                    }
            if not metrics.get("labels_total"):
                answer["note"] = (
                    "The dataset has no labels, so false_alarms counts every "
                    "separate alarm. alarming_results counts the results above "
                    "the boundary, several to one alarm. `alarms` lists when "
                    "they were."
                )
    return answer


ALARM_RESULTS = 2000
# Pages of alarmed results read to count the alarms: 50,000 results.
ALARM_PAGES = 25
ALARMS_LISTED = 20
# Several results in a row make one alarm, so the count of results says so.
ALARMING = "alarming_results"
# What each reason a replayed value gave no result stands for.
STATS = {
    "missing_reading": "no value of another bound reading had arrived yet",
    "waiting_for_reading": (
        "held until the other readings' next values arrived; usual with "
        "several readings, as each observation takes one value of each"
    ),
    "stale_reading": (
        "another reading's latest value was too old to pair with; hold an "
        "input sent only when it changes in the source step's `hold`"
    ),
    "pipeline_observation_rejected": (
        "a step skipped it, such as a division by 0 or a gate that held it back"
    ),
}


def _renamed(item: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    return {names.get(key, key): value for key, value in item.items()}


# A run's `strategy` names what its results are, not the starter it came from.
RESULTS_ARE = {
    "adaptive_stream": "scores against a threshold",
    "static_baseline": "p-values of a conformal martingale",
}


def _results_are(item: dict[str, Any]) -> dict[str, Any]:
    if "strategy" not in item:
        return item
    strategy = item.pop("strategy")
    return item | {"results_are": RESULTS_ARE.get(strategy, strategy)}


def _runs(results: list[dict], sequence: str, timestamp: str) -> list[dict]:
    """Alarmed results in a row make one alarm: when it began and ended, and
    the sequences it spans."""
    episodes: list[dict[str, Any]] = []
    for item in results:
        if episodes and item[sequence] == episodes[-1]["last"] + 1:
            episodes[-1] |= {"end": item[timestamp], "last": item[sequence]}
            episodes[-1]["results"] += 1
        else:
            episodes.append(
                {
                    "start": item[timestamp],
                    "end": item[timestamp],
                    "results": 1,
                    "first": item[sequence],
                    "last": item[sequence],
                }
            )
    return episodes


def _public(episode: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in episode.items() if key not in SEQUENCES}


SEQUENCES = {"first", "last"}


async def _alarmed(api: Api, path: str) -> tuple[list[dict], bool]:
    """Every alarmed result of a run, page by page, and whether that is all."""
    results: list[dict] = []
    after = None
    for _ in range(ALARM_PAGES):
        query: dict[str, Any] = {"alarm": "true", "limit": ALARM_RESULTS}
        if after is not None:
            query["after"] = after
        page = await api.get(f"{path}/results", query)
        results.extend(page.get("items", []))
        after = page.get("next_after")
        if after is None:
            return results, True
    return results, False


def _labelled(episode: dict[str, Any], labels: list[dict[str, Any]]) -> bool:
    """Whether an alarm overlaps a label of the dataset, such as an injected
    fault, rather than being a false alarm."""
    return any(
        item.get("start_at") is not None
        and item.get("end_at") is not None
        and parse_utc_timestamp(episode["start"]) <= parse_utc_timestamp(item["end_at"])
        and parse_utc_timestamp(item["start_at"]) <= parse_utc_timestamp(episode["end"])
        for item in labels
    )


def _episodes(
    results: list[dict], complete: bool, metrics: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The alarms of a test as an agent reads them, false alarms first when
    the dataset has labels, and the first few with the sequences they span,
    to read around."""
    metrics = metrics or {}
    episodes = _runs(results, "sequence", "timestamp")
    labels = metrics.get("labels") or []
    if labels:
        for item in episodes:
            item["false_alarm"] = not _labelled(item, labels)
        # Stable: in time order within each kind.
        episodes.sort(key=lambda item: not item["false_alarm"])
    answer: dict[str, Any] = {
        "count": len(episodes),
        "listed": [_public(item) for item in episodes[:ALARMS_LISTED]],
        "complete": complete,
    }
    if seconds := metrics.get("evaluated_seconds"):
        answer["per_day"] = round(len(episodes) * 86400 / seconds, 2)
    if len(episodes) > ALARMS_LISTED:
        answer["note"] = f"The first {ALARMS_LISTED} of {len(episodes)} are listed."
    if not complete:
        answer["note"] = (
            f"Over {len(results)} results alarmed; the alarms are counted in "
            "those only, so there are more."
        )
    return answer, episodes[:EXCERPTS]


EXCERPTS = 5
AROUND = 6
EXCERPT_RESULTS = 60


async def _excerpt(api: Api, path: str, episode: dict[str, Any]) -> list[list]:
    """The results from a few before an alarm to a few after it, as rows of
    time, score, threshold and alarm."""
    first = max(episode["first"] - AROUND, 0)
    span = episode["last"] + AROUND - first + 1
    query: dict[str, Any] = {"limit": min(span, EXCERPT_RESULTS)}
    if first > 0:
        query["after"] = first - 1
    page = await api.get(f"{path}/results", query)
    return [
        [item["timestamp"], item["score"], item["threshold"], item["alarm"]]
        for item in page.get("items", [])
    ]


def _unscored(run: dict) -> str:
    """Zero alarms reads as a good design; say when it only means no scores."""
    settings = (run.get("definition") or {}).get("settings") or {}
    warm_up = _windows(settings, WARM_UP_WINDOWS)
    needed = f" its warm-up of {warm_up} observations" if warm_up else " its warm-up"
    return (
        f"Nothing was scored: the replay gave {run.get('result_count', 0)} "
        f"observations, which{needed} used up. The alarm count says nothing "
        "about the design yet. Test more days once they are recorded, or "
        "shorten training_window_size and calibration_window_size to try it."
    )


class Proposal(Args):
    name: str = Field(
        min_length=1, max_length=120, description="The name the monitor would carry."
    )
    rationale: MonitorRationale = Field(
        description="Why it is worth running: one or two sentences per field."
    )
    reason: str | None = Field(
        default=None,
        description="Anything the four fields leave out. Usually not needed.",
    )
    definition: Design = Field(description=DESIGN)
    layout: Design | None = Field(default=None, description=LAYOUT)
    bindings: dict[str, str] = Field(min_length=1, description=BINDINGS)
    test_run_id: str | None = Field(
        default=None,
        description=(
            "The `run_id` of the test that supports it: one that succeeded, on "
            "this very design. Test again after any change but a title."
        ),
    )
    replace_monitor_id: str | None = Field(
        default=None,
        description="A running monitor the design is meant to take the place of.",
    )


@tool(Proposal, changes=True)
async def propose_design(api: Api, args: Proposal):
    """Hand a design to a member to decide on. This is how a design of yours
    comes to run: a member opens it on the canvas, reads your reason and
    starts or declines it. The design must check without errors. Propose once
    it is tested, and say in the rationale's evidence what the test showed."""
    made = await api.post("/v1/pipeline-proposals", _sent(args))
    # Read back as a member opens it: readings by name, the test's figures.
    made = await api.get(f"/v1/pipeline-proposals/{made['id']}")
    if args.replace_monitor_id is None:
        try:
            waiting = await api.get("/v1/pipeline-proposals", {"status": "open"})
        except ApiRefusal:
            # The proposal is made; a hint that cannot be read must not hide it.
            return made
        room = _room(waiting.get("capacity"))
        if room is not None and room["free"] == 0:
            made["note"] = (
                f"All {room['limit']} monitor places are taken, so a member who "
                "accepts this cannot start it until a monitor stops or the limit "
                "is raised. Say so in your report to them."
            )
    return made


class Proposals(Args):
    status: Literal["open", "accepted", "declined", "withdrawn"] | None = Field(
        default=None, description="Only proposals in this state."
    )


@tool(Proposals)
async def list_proposals(api: Api, args: Proposals):
    """The proposals, the newest first, without their designs: who made each,
    whether it still waits, and for a decided one who decided and their
    `decision_note`. Read it to learn what became of your proposals and why one
    was declined."""
    return await api.get("/v1/pipeline-proposals", _sent(args))


class ProposalRef(Args):
    proposal_id: str


@tool(ProposalRef, changes=True)
async def withdraw_proposal(api: Api, args: ProposalRef):
    """Take back a proposal of yours that still waits, for example before you
    propose a better design in its place."""
    return await api.post(
        f"/v1/pipeline-proposals/{_segment(args.proposal_id)}/withdraw"
    )


class Blocks(Args):
    pass


@tool(Blocks)
async def list_blocks(api: Api, args: Blocks):
    """Saved blocks, steps a design copies in with `add_block`; one ending in
    a detector is a whole scorer. Each says who saved it and what its test
    found."""
    listed = await api.get("/v1/pipeline-blocks")
    return {
        "blocks": [
            {
                key: item[key]
                for key in (
                    "id",
                    "name",
                    "description",
                    "author",
                    "evidence",
                    "study_id",
                    "steps",
                )
                if item.get(key) not in (None, "")
            }
            for item in listed["items"]
        ]
    }


class BlockStep(Args):
    component: str = Field(min_length=1, max_length=160)
    params: dict[str, Any] = Field(default_factory=dict)
    label: str | None = Field(default=None, max_length=120)


class SaveBlock(Args):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(
        min_length=1, max_length=2000, description="What it catches, and when."
    )
    steps: list[BlockStep] = Field(
        min_length=1, max_length=16, description="In order; a detector may end it."
    )
    study_id: str = Field(description="A finished study that ran these steps.")


@tool(SaveBlock, changes=True)
async def save_block(api: Api, args: SaveBlock):
    """Keep steps that worked as a block members add from the composer's
    palette and agents with `add_block`: such as a score you invented with
    formula and rolling steps ending in rule.score. It shows the headline of
    the study that tested it."""
    return await api.post("/v1/pipeline-blocks", _sent(args))


class Mine(Args):
    block_id: str | None = None
    run_id: str | None = None
    dataset_id: str | None = None
    proposal_id: str | None = None
    study_id: str | None = None
    suite_id: str | None = None
    experiment_id: str | None = None
    investigation_id: str | None = None


@tool(Nothing)
async def list_my_tests(api: Api, args: Nothing):
    """The datasets and tests your key made, the newest first."""
    datasets = await api.get("/v1/dojo/datasets", {"mine": "true", "limit": 100})
    runs = await api.get("/v1/dojo/runs", {"mine": "true", "limit": 100})
    return {
        "datasets": [
            {key: item[key] for key in ("id", "name", "created_at")}
            for item in datasets["items"]
        ],
        "tests": [
            {
                "run_id": item["id"],
                "dataset_id": item["dataset_id"],
                "name": item["name"],
                "status": item["status"],
                "created_at": item["created_at"],
            }
            for item in runs["items"]
        ],
        "more": bool(datasets.get("next_offset") or runs.get("next_offset")),
    }


@tool(Mine, deletes=True)
async def delete_mine(api: Api, args: Mine):
    """Delete one thing your key made: a test, study or experiment, cancelled
    first if it runs; a dataset with only your tests on it; a suite with only your
    studies; an investigation nobody reviewed; a block you saved; or a proposal
    once withdrawn or declined. A test a proposal, monitor or investigation
    cites stays."""
    named = _sent(args)
    if len(named) != 1:
        raise ApiRefusal(
            422,
            "Name one of run_id, dataset_id, study_id, suite_id, experiment_id, "
            "investigation_id, proposal_id or block_id",
        )
    direct = {
        "investigation_id": "/v1/dojo/investigations",
        "proposal_id": "/v1/pipeline-proposals",
        "block_id": "/v1/pipeline-blocks",
    }
    [(name, identifier)] = named.items()
    if name in direct:
        await api.delete(f"{direct[name]}/{_segment(identifier)}")
    elif args.experiment_id is not None:
        await _delete_experiment(api, args.experiment_id)
    elif args.study_id is not None:
        await _study_ended(api, args.study_id)
        await api.delete(f"/v1/dojo/studies/{_segment(args.study_id)}")
    elif args.suite_id is not None:
        await _delete_suite(api, args.suite_id)
    elif args.dataset_id is not None:
        runs = await api.get(
            "/v1/dojo/runs",
            {"dataset_id": args.dataset_id, "mine": "true", "limit": 100},
        )
        for item in runs["items"]:
            await _ended(api, item)
        await api.delete(f"/v1/dojo/datasets/{_segment(args.dataset_id)}")
    elif args.run_id is not None:
        path = f"/v1/dojo/runs/{_segment(args.run_id)}"
        await _ended(api, await api.get(path))
        await api.delete(path)
    return {"deleted": named}


async def _delete_experiment(api: Api, experiment_id: str) -> None:
    path = f"/v1/dojo/experiments/{_segment(experiment_id)}"
    for cell in (await api.get(path))["cells"]:
        if cell["study_id"] is not None:
            await _study_ended(api, cell["study_id"])
    await api.delete(path)


async def _delete_suite(api: Api, suite_id: str) -> None:
    studies = await api.get("/v1/dojo/studies", {"suite_id": suite_id, "limit": 100})
    for item in studies["items"]:
        await _study_ended(api, item["id"])
    await api.delete(f"/v1/dojo/suites/{_segment(suite_id)}")


class DatasetRef(Args):
    dataset_id: str | None = Field(default=None, description="Out: list them.")


@tool(DatasetRef)
async def get_dataset(api: Api, args: DatasetRef):
    """Without an id, the Dojo's datasets, the newest first. With one, its
    series, its labels and the labels proposed for it that still wait."""
    if args.dataset_id is None:
        page = await api.get("/v1/dojo/datasets", {"limit": 100})
        keys = ("id", "name", "description", "start_at", "end_at")
        return {
            "datasets": [{key: item[key] for key in keys} for item in page["items"]]
        }
    path = f"/v1/dojo/datasets/{_segment(args.dataset_id)}"
    dataset = await api.get(path)
    keys = ("id", "start_at", "end_at", "note", "rule")
    labels = (await api.get(f"{path}/labels"))["items"]
    if _hidden(dataset):
        labels = [
            item
            for item in labels
            if not (item.get("note") or "").startswith("Injected")
        ]
    return {
        "id": dataset["id"],
        "name": dataset["name"],
        "series": [
            {key: item[key] for key in ("name", "unit", "start_at", "end_at")}
            for item in dataset["series"]
        ],
        "labels": [
            {key: item.get(key) for key in (*keys, "suggested_by_agent")}
            for item in labels
        ],
        "pending_labels": [
            {key: item.get(key) for key in (*keys, "created_by_agent")}
            for item in (await api.get(f"{path}/pending-labels"))["items"]
        ],
    }


async def _series_path(api: Api, dataset_id: str, name: str) -> str:
    """The route of a dataset's series, found by its name."""
    path = f"/v1/dojo/datasets/{_segment(dataset_id)}"
    dataset = await api.get(path)
    found = next((item for item in dataset["series"] if item["name"] == name), None)
    if found is None:
        names = ", ".join(item["name"] for item in dataset["series"])
        raise ApiRefusal(404, f"No series {name!r}; the dataset has {names}")
    return f"{path}/series/{_segment(found['id'])}"


class DatasetValues(Args):
    dataset_id: str
    series: str = Field(description="Its name.")
    after: datetime | None = Field(default=None, description="Pass `next_after`.")
    limit: int = Field(default=1000, ge=1, le=2000)


@tool(DatasetValues)
async def get_dataset_values(api: Api, args: DatasetValues):
    """The values of a dataset's series in time order, a page at a time."""
    series = await _series_path(api, args.dataset_id, args.series)
    query: dict[str, Any] = {"limit": args.limit}
    if args.after is not None:
        query["after"] = args.after.isoformat()
    page = await api.get(f"{series}/points", query)
    return {
        "rows": [[item["timestamp"], item["value"]] for item in page["items"]],
        "next_after": page.get("next_after"),
    }


class SeriesProfileQuery(Args):
    dataset_id: str
    series: str | None = Field(
        default=None, description="Leave out for the whole dataset."
    )


@tool(SeriesProfileQuery)
async def profile_series(api: Api, args: SeriesProfileQuery):
    """A dataset's series, which move together, its labels; or one series'
    autocorrelation."""
    path = f"/v1/dojo/datasets/{_segment(args.dataset_id)}"
    if args.series is None:
        return await api.get(f"{path}/profile")
    series = await _series_path(api, args.dataset_id, args.series)
    return await api.get(f"{series}/profile")


class ProposedLabel(Args):
    start_at: datetime
    end_at: datetime
    note: str = Field(default="", max_length=500)


class LabelProposal(Args):
    dataset_id: str
    condition: str | None = Field(
        default=None,
        max_length=512,
        description="Label where this holds, as a Gate step writes it over the "
        "series: `speed > 3000 and temperature > 80`.",
    )
    min_duration_seconds: float = Field(default=0, ge=0)
    merge_gap_seconds: float = Field(default=0, ge=0)
    labels: list[ProposedLabel] | None = Field(
        default=None, max_length=200, description="Or intervals you chose."
    )
    rule: str = Field(default="", max_length=500, description="How you chose `labels`.")
    note: str = Field(default="", max_length=500)
    replace: bool = Field(
        default=False, description="Take back your waiting labels here first."
    )


@tool(LabelProposal, changes=True)
async def propose_labels(api: Api, args: LabelProposal):
    """Propose labels on a dataset where a condition holds, or as intervals.
    A member adds or dismisses each; until then they score no test. Intervals
    on a label are left out and counted in `skipped`."""
    path = f"/v1/dojo/datasets/{_segment(args.dataset_id)}/pending-labels"
    if (args.condition is None) == (args.labels is None):
        raise ApiRefusal(422, "Give a condition or labels, not both")
    if args.condition is not None:
        body = _sent(args)
        for key in ("dataset_id", "labels", "rule"):
            body.pop(key, None)
        return await api.post(f"{path}/by-rule", body)
    labels = [item.model_dump(mode="json") for item in args.labels or []]
    return await api.post(
        path, {"labels": labels, "rule": args.rule, "replace": args.replace}
    )


class SuiteRef(Args):
    suite_id: str | None = Field(default=None, description="Out: list them.")


_TOTALS = ("vus_pr", "pr_auc", "auroc", "detection_rate", "labels_detected")


def _study(item: Mapping[str, Any]) -> dict[str, Any]:
    """A study as an agent reads it: its state and the averages over the suite."""
    totals = item["totals"]
    return {
        "study_id": item["id"],
        "name": item["name"],
        "complete": item["complete"],
        "runs": item["runs"],
        **{key: totals[key] for key in _TOTALS},
        "labels_scored": totals["labels_scored"],
        "median_false_alarms_per_day": totals["median_false_alarms_per_day"],
        **(
            {"by_agent": item["created_by_agent"]}
            if item.get("created_by_agent")
            else {}
        ),
    }


@tool(SuiteRef)
async def get_suite(api: Api, args: SuiteRef):
    """Without an id, the benchmark suites: fixed sets of labelled datasets.
    With one, its datasets and studies, the complete ones ranked."""
    if args.suite_id is None:
        page = await api.get("/v1/dojo/suites", {"limit": 100})
        keys = ("id", "name", "description", "datasets", "studies", "reviewed")
        return {"suites": [{key: item[key] for key in keys} for item in page["items"]]}
    suite = await api.get(f"/v1/dojo/suites/{_segment(args.suite_id)}")
    return {
        "id": suite["id"],
        "name": suite["name"],
        "reviewed": suite["reviewed"],
        "datasets": [
            {key: item[key] for key in ("dataset_id", "name", "series_names", "labels")}
            for item in suite["items"]
        ],
        "leaderboard": [_study(item) for item in suite["leaderboard"]],
        "unfinished": [_study(item) for item in suite["unfinished"]],
    }


class SuiteMade(Args):
    name: str = Field(min_length=1, max_length=120)
    dataset_ids: list[str] = Field(default_factory=list, max_length=50)
    faults_of: str | None = Field(
        default=None,
        description="Instead: a dataset to copy with planted faults.",
    )
    protocol: Literal["screening-v1", "full-v1"] | None = None
    purpose: Literal["practice", "test"] = "practice"
    warmup_values: int | None = Field(default=None, ge=1)
    window_values: int | None = Field(default=None, ge=4)
    copies: int = Field(default=8, ge=1, le=20)
    seed: int = Field(default=0, ge=0, lt=1 << 31)


@tool(SuiteMade, changes=True)
async def create_suite(api: Api, args: SuiteMade):
    """Put labelled datasets in a suite to run studies on, or, with
    `faults_of`, labelled copies of one with faults written in, the way to
    test on unlabelled history. A member reviews a suite your key made."""
    if (args.faults_of is None) == (not args.dataset_ids):
        raise ApiRefusal(422, "Give dataset_ids or faults_of, not both")
    if args.faults_of is None:
        body = {"name": args.name, "dataset_ids": args.dataset_ids}
        suite = await api.post("/v1/dojo/suites", body)
    else:
        body = {
            "name": args.name,
            "dataset_id": args.faults_of,
            "copies": args.copies,
            "seed": args.seed,
        }
        if args.protocol is not None:
            body |= args.model_dump(
                include={"protocol", "purpose", "warmup_values", "window_values"},
                exclude_none=True,
            )
        suite = await api.post("/v1/dojo/suites/faults", body)
    return {"suite_id": suite["id"], "datasets": len(suite["items"])}


class StudyMade(Args):
    suite_id: str
    definition: Design = Field(description=DESIGN)
    bindings: dict[str, str] = Field(
        default_factory=dict,
        description="Slot id to series name. Out: the only series, or one named so.",
    )
    name: str = Field(default="Study by an agent", min_length=1, max_length=120)


@tool(StudyMade, changes=True)
async def run_study(api: Api, args: StudyMade):
    """Replay one design on every dataset of a suite; then get_study."""
    study = await api.post("/v1/dojo/studies", _sent(args))
    return {"study_id": study["id"], "runs": len(study["items"])}


class StudyRef(Args):
    study_id: str
    wait_seconds: int = WAIT
    compare_with: str | None = Field(
        default=None, description="A complete study of the same suite."
    )
    metric: Literal["vus_pr", "pr_auc", "auroc", "detection_rate"] = "vus_pr"


def _finished(study: Mapping[str, Any]) -> bool:
    return _runs_ended(study) and not study["metrics_pending"]


@tool(StudyRef)
async def get_study(api: Api, args: StudyRef):
    """A study's averages over its suite and each dataset's scores, once its
    runs end. With `compare_with`, both paired by dataset on `metric`: wins,
    losses, mean difference and a Wilcoxon p-value, which holds for these
    datasets only."""
    path = f"/v1/dojo/studies/{_segment(args.study_id)}"
    study = await _settled(lambda: api.get(path), _finished, args.wait_seconds)
    items = []
    for item in study["items"]:
        metrics = item.get("metrics") or {}
        scores = metrics.get("scores") or {}
        items.append(
            {
                "dataset": item["dataset_name"],
                "run_id": item["run_id"],
                "status": item["status"],
                **({"error": item["error"]} if item.get("error") else {}),
                **(
                    {
                        "vus_pr": scores.get("vus_pr"),
                        "pr_auc": scores.get("pr_auc"),
                        "auroc": scores.get("auroc"),
                        "detected": f"{metrics['labels_detected']} of "
                        f"{metrics['labels_scored']}",
                        "false_alarms_per_day": metrics["false_alarms_per_day"],
                    }
                    if metrics
                    else {}
                ),
            }
        )
    answer = {**_study(study), "datasets": items}
    if report := study.get("protocol"):
        answer["protocol"] = _protocol(report)
        # Every copy has one fault: the profile says more than the list.
        answer["datasets"] = [item for item in items if item["status"] != "succeeded"]
        answer["runs"] = {item["dataset"]: item["run_id"] for item in items}
    if args.compare_with is not None:
        answer["comparison"] = await api.get(
            f"/v1/dojo/suites/{_segment(study['suite_id'])}/comparison",
            {
                "baseline": args.compare_with,
                "challenger": args.study_id,
                "metric": args.metric,
            },
        )
    return answer


class ExperimentDesign(Args):
    name: str = Field(min_length=1, max_length=120)
    definition: Design = Field(description=DESIGN)
    bindings: dict[str, str] = Field(default_factory=dict)


class ExperimentMade(Args):
    name: str = Field(min_length=1, max_length=120)
    designs: list[ExperimentDesign] = Field(min_length=1, max_length=20)
    suite_ids: list[str] = Field(min_length=1, max_length=20)
    grid: dict[str, list[Any]] = Field(
        default_factory=dict,
        description="Setting path (settings.<name> or nodes.<step id>.params."
        "<name>) to the values to try, applied to every design.",
    )
    repeat_over: list[str] = Field(
        default_factory=list,
        description="Grid keys that are repeats, such as a seed: folded into "
        "a mean and spread instead of making arms.",
    )


@tool(ExperimentMade, changes=True)
async def run_experiment(api: Api, args: ExperimentMade):
    """Run designs × grid values × suites as one study per cell; then
    get_experiment. Every combination of the grid's other keys makes an arm
    of each design."""
    experiment = await api.post("/v1/dojo/experiments", _sent(args))
    return {
        "experiment_id": experiment["id"],
        "arms": [item["name"] for item in experiment["arm_list"]],
        "studies": experiment["studies"],
    }


class ExperimentRef(Args):
    experiment_id: str
    metric: str = Field(
        default="scores.vus_pr",
        description="Any number of a run's metrics by path; `metrics` lists them.",
    )
    baseline: str | None = Field(default=None, description="An arm; the first.")
    objectives: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="For trade-offs, 2 or more of <metric>:max or :min.",
    )
    constraints: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="Limits such as false_alarms_per_day<=1.",
    )
    wait_seconds: int = WAIT


@tool(ExperimentRef)
async def get_experiment(api: Api, args: ExperimentRef):
    """An experiment's table on `metric`: per arm and suite the mean, spread
    and repeats, and each arm against the baseline paired by dataset and
    repeat with a Wilcoxon p-value. With `objectives`, also the Pareto front
    within `constraints`. Call it again while not `complete`."""
    experiment = f"/v1/dojo/experiments/{_segment(args.experiment_id)}"
    path = f"{experiment}/table"
    query = {"metric": args.metric}
    if args.baseline is not None:
        query["baseline"] = args.baseline
    table = await _settled(
        lambda: api.get(path, query), lambda item: item["complete"], args.wait_seconds
    )
    view = await api.get(experiment)
    columns = [item["name"] for item in table["suites"]]

    def cell(item: Mapping[str, Any]) -> list[Any]:
        value = item["value"]
        return [value["mean"], value["sd"], value["repeats"], item["pending"]]

    return {
        "metric": table["metric"],
        "complete": table["complete"],
        "baseline": table["baseline"],
        "columns": [*columns, "overall"],
        "rows": {
            arm: [
                *(cell(item) for item in table["cells"] if item["arm"] == arm),
                *(cell(item) for item in table["overall"] if item["arm"] == arm),
            ]
            for arm in table["arms"]
        },
        "against_baseline": table["comparisons"],
        "metrics": table["metrics"],
        "studies": {
            arm["name"]: [
                cell["study_id"]
                for cell in view["cells"]
                if cell["arm"] == arm["name"] and cell["study_id"]
            ]
            for arm in view["arm_list"]
        },
        "note": "Each cell is [mean, sd, repeats, runs pending], a mean over "
        "every run of the arm, fault copies alike: false alarms there count "
        "outside each copy's fault, so the budget is read from get_study's "
        "protocol, on the clean copy alone. `studies` "
        "names each arm's studies; get_study gives their runs, which a case "
        "cites. The export route gives every run with its dataset, "
        "fingerprint and code version.",
        **(await _front(api, experiment, args) if args.objectives else {}),
    }


async def _front(api: Api, experiment: str, args: ExperimentRef) -> dict[str, Any]:
    front = await api.get(
        f"{experiment}/front",
        {"objective": args.objectives, "constraint": args.constraints},
    )
    return {
        "front": front["front"],
        "trade_offs": [
            {
                "arm": item["arm"],
                "rank": item["rank"],
                "values": [value["mean"] for value in item["values"]],
                **({"breaks": item["violations"]} if item["violations"] else {}),
            }
            for item in front["points"]
        ],
    }


class Entry(Args):
    kind: Literal["protocol", "note", "evidence", "case", "conclusion"]
    text: str = Field(min_length=1, max_length=8000)
    cites: str = Field(
        default="",
        pattern=r"^((experiment|study|run|proposal):.+)?$",
        description="experiment:<id>, study:<id> or run:<id>; a conclusion's "
        "proposal:<id>.",
    )
    objectives: list[str] = Field(default_factory=list, description="Its front.")
    metric: str = Field(default="", description="Its table.")
    window: list[datetime] = Field(
        default_factory=list, max_length=2, description="A case: start, end."
    )
    reading: Literal["supports", "contradicts", "unclear"] | None = Field(
        default=None, description="Only on a case: what its window shows."
    )

    def sent(self) -> dict[str, Any]:
        kind, _, cited = self.cites.partition(":")
        body: dict[str, Any] = {"kind": self.kind, "text": self.text}
        if cited:
            body[f"{kind}_id"] = cited
        if self.objectives:
            body["objectives"] = self.objectives
        if self.metric:
            body["metric"] = self.metric
        if len(self.window) == 1:
            raise ApiRefusal(422, "A window is a start and an end")
        if self.window:
            body["start_at"], body["end_at"] = (
                item.isoformat() for item in self.window
            )
        if self.reading:
            body["reading"] = self.reading
        return body


class Investigate(Args):
    investigation_id: str | None = Field(default=None, description="Out: open one.")
    question: str | None = Field(default=None, max_length=300)
    context: str = Field(default="", max_length=4000)
    entries: list[Entry] = Field(default_factory=list, max_length=20)


@tool(Investigate, changes=True)
async def investigate(api: Api, args: Investigate):
    """Open an investigation (a question) or add to one; members review it in
    the web app. Write a protocol before the evidence; evidence cites one
    experiment, study or run; a case is a run window you judged; a conclusion,
    only in your own, may name the proposal that changes the method. Entries
    are never edited."""
    if args.investigation_id is None:
        if not args.question:
            raise ApiRefusal(422, "Give a question or an investigation_id")
        opened = await api.post(
            "/v1/dojo/investigations",
            {"question": args.question, "context": args.context},
        )
        investigation_id = opened["id"]
    else:
        investigation_id = args.investigation_id
    path = f"/v1/dojo/investigations/{_segment(investigation_id)}"
    for item in args.entries:
        await api.post(f"{path}/entries", item.sent())
    view = await api.get(path)
    return {
        "investigation_id": investigation_id,
        "status": view["status"],
        "entries": view["entries"],
    }


class InvestigationRef(Args):
    investigation_id: str | None = Field(default=None, description="Out: list.")
    status: str | None = Field(
        default=None, description="Listing: concluded waits for review."
    )


@tool(InvestigationRef)
async def get_investigation(api: Api, args: InvestigationRef):
    """An investigation's record in order, with each member's review, or the
    list of investigations."""
    if args.investigation_id is None:
        query = {"limit": 100, **({"status": args.status} if args.status else {})}
        listing = await api.get("/v1/dojo/investigations", query)
        keys = ("id", "question", "status", "created_by_agent", "updated_at")
        return [{key: item[key] for key in keys} for item in listing["items"]]
    view = await api.get(f"/v1/dojo/investigations/{_segment(args.investigation_id)}")
    shown = ("created_at", "dataset_id", "id")
    return {
        "question": view["question"],
        "context": view["context"],
        "status": view["status"],
        "record": [
            {
                key: value
                for key, value in item.items()
                if key not in shown and value not in (None, [], False)
            }
            for item in view["record"]
        ],
    }


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def _protocol(report: Mapping[str, Any]) -> dict[str, Any]:
    """A protocol study as an agent reads it: the budget, then each family."""
    keys = ("caught", "scored", "half", "ninety", "adjusted_detection_rate")
    return {
        "headline": report["headline"],
        "within_budget": report["within_budget"],
        "false_alarms_per_day": report["false_alarms_per_day"],
        "alarm_share": report["alarm_share"],
        "budget": {
            "per_day": report["budget_per_day"],
            "share": report["budget_share"],
        },
        "adjusted_detection_rate": report["adjusted_detection_rate"],
        "simple_rules_caught": f"{report['simple_rules_caught']} of {report['faults']}",
        "simple_rules_false_alarms_per_day": report[
            "simple_rules_false_alarms_per_day"
        ],
        "simple_rules_within_budget": report["simple_rules_within_budget"],
        "caught_beyond_rules": report["caught_beyond_rules"],
        "families": [
            {
                "family": item["title"],
                **{key: item[key] for key in keys},
                "measure": item["measure"],
                "simple_rules": item["simple_rules_caught"],
                "beyond_rules": item["caught_beyond_rules"],
                "median_delay_seconds": item["median_delay_seconds"],
                "separation": _round(item.get("separation")),
                **(
                    {"sigmas_at_detection": item["median_sigmas_at_detection"]}
                    if item["median_sigmas_at_detection"] is not None
                    else {}
                ),
                "by_level": [
                    [
                        level["level"],
                        level["caught"],
                        level["scored"],
                        _round(level.get("separation")),
                    ]
                    for level in item["levels"]
                ],
            }
            for item in report["families"]
        ],
        "clean_scores": report.get("clean_scores"),
        **({"untestable": report["untestable"]} if report["untestable"] else {}),
        "note": "by_level lists [size, caught, scored, separation]; separation "
        "is the chance that a score inside the fault is more unusual than one "
        "of the clean copy, before any threshold: 0.5 is chance, 1 complete. "
        "A family with a high separation and few catches needs a better "
        "threshold or calibration, not a better score; clean_scores shows "
        "where the clean copy's scores lie. half and ninety are "
        "the sizes caught half and nine in ten of the time, in sigmas or as a "
        "noise factor. Catches count only where the clean copy stayed quiet. "
        f"The simple rules alarm on a value more than {RULE_SIGMAS:g} sigma "
        "from the median of the window_values values before it, "
        f"{RULE_REPEATS} equal values in a row, or a silence of more than "
        f"{GAP_FACTOR} typical intervals; they catch a "
        "fault when one fires inside its label, and simple_rules_* say how "
        "often they fire on the clean copy. beyond_rules counts catches the "
        "simple rules miss; a design held to the budget earns its place there, "
        "not by matching rules that are over it.",
    }


async def _ended(api: Api, run: dict[str, Any]) -> None:
    """Cancel a run that still waits or runs, and wait for its end."""
    if _run_ended(run):
        return
    path = f"/v1/dojo/runs/{_segment(run['id'])}"
    await api.post(f"{path}/cancel")
    run = await _settled(lambda: api.get(path), _run_ended, CANCEL_WAIT)
    if not _run_ended(run):
        raise ApiRefusal(
            409,
            f"Test {run['id']} is cancelled and still ending; call delete_mine "
            "again in a few seconds.",
        )


async def _study_ended(api: Api, study_id: str) -> None:
    """Cancel a study whose runs still wait or run, and wait for their end."""
    path = f"/v1/dojo/studies/{_segment(study_id)}"
    if _runs_ended(await api.get(path)):
        return
    await api.post(f"{path}/cancel")
    if not _runs_ended(await _settled(lambda: api.get(path), _runs_ended, CANCEL_WAIT)):
        raise ApiRefusal(
            409,
            f"Study {study_id} is cancelled and still ending; call delete_mine "
            "again in a few seconds.",
        )


ACTIVE_RUN = {"queued", "running"}


def _run_ended(run: Mapping[str, Any]) -> bool:
    return run["status"] not in ACTIVE_RUN


def _runs_ended(study: Mapping[str, Any]) -> bool:
    """Whether none of a study's runs waits or runs."""
    return not any(study["runs"].get(key) for key in ACTIVE_RUN)


# A running replay ends at the worker's next beat, within seconds.
CANCEL_WAIT = 30


def _started_by(monitor: Mapping[str, Any]) -> dict[str, Any] | None:
    origin = monitor.get("origin")
    if not origin:
        return None
    return {"author": origin["author"], "kind": origin["author_kind"]}


def _monitor(monitor: Mapping[str, Any]) -> dict[str, Any]:
    """What list_monitors and get_monitor both say of a monitor, first."""
    return {
        "id": monitor["id"],
        "name": monitor.get("display_name"),
        "active": monitor.get("active"),
        "shadow": monitor.get("shadow", False),
        "reading_ids": monitor.get("reading_ids", []),
        "started_at": monitor.get("created_at"),
    }


def _mine(monitor: Mapping[str, Any], me: str) -> bool:
    origin = monitor.get("origin") or {}
    return origin.get("author_kind") == "agent" and origin.get("author") == me


class Monitors(Args):
    active: bool | None = Field(
        default=None,
        description="true keeps the monitors that run, false the stopped ones.",
    )
    mine: bool = Field(
        default=False, description="true keeps the monitors your key started."
    )


@tool(Monitors)
async def list_monitors(api: Api, args: Monitors):
    """The monitors, each with its name, whether it runs and in shadow, the
    readings it holds, when it started, who started it, and `mine` where your
    key did. Read it to find your monitors and to see which readings are
    taken: a reading belongs to one monitor at a time."""
    params = {"active": args.active} if args.active is not None else None
    monitors = await api.get("/v1/monitors", params)
    me = api.agent.name
    listed = [
        {
            **_monitor(item),
            "started_by": _started_by(item),
            "mine": _mine(item, me),
        }
        for item in monitors
    ]
    return [item for item in listed if item["mine"] or not args.mine]


class MonitorRef(Args):
    monitor_id: str = Field(
        description="Id of a monitor, as list_monitors or get_start gives it."
    )


@tool(MonitorRef)
async def get_monitor(api: Api, args: MonitorRef):
    """One monitor: whether it runs and in shadow, its readings and how it is
    doing, who started it, the rationale they gave, the test behind it, and
    every start and stop since. Read its design with get_design."""
    monitor = await api.get(f"/v1/monitors/{_segment(args.monitor_id)}")
    origin = monitor.get("origin")
    return {
        **_monitor(monitor),
        "status": monitor.get("operational_status") or {},
        "mine": _mine(monitor, api.agent.name),
        "origin": origin,
    }


class Values(Args):
    reading_id: str
    start: datetime = Field(description="From when, as an ISO 8601 time.")
    end: datetime | None = Field(default=None, description="Until when; now if out.")
    points: int = Field(
        default=200,
        ge=10,
        le=500,
        description="About this many rows.",
    )


@tool(Values)
async def get_values(api: Api, args: Values):
    """Recorded values of one reading over a time range, to look at what a
    profile, a test or an alarm points at. A short range answers with every
    value; a longer one with the first, last, lowest and highest of each
    stretch: recorded values, never a mean, so a step survives."""
    query = {
        "start": args.start.isoformat(),
        # Each bucket is drawn as columns of up to four real values each.
        "buckets": max(10, math.ceil(args.points / VALUES_PER_BUCKET)),
        "view": "raw",
    } | ({"end": args.end.isoformat()} if args.end else {})
    history = await api.get(
        f"/v1/readings/{_segment(args.reading_id)}/measurements/buckets", query
    )
    points = history.get("points", [])
    if history.get("representation") == "mean":
        columns = ["time", "mean", "min", "max", "count"]
        rows = [
            [
                item["timestamp"],
                item["value"],
                item.get("minimum"),
                item.get("maximum"),
                item.get("count"),
            ]
            for item in points
        ]
    else:
        columns = ["time", "value"]
        rows = [[item["timestamp"], item["value"]] for item in points]
    answer: dict[str, Any] = {
        "reading_id": args.reading_id,
        "columns": columns,
        "rows": rows,
    }
    if history.get("interval_ms"):
        answer["stretch_seconds"] = history["interval_ms"] / 1000
    if history.get("column_ms"):
        answer["note"] = (
            "More values than rows: each stretch keeps its first, last, lowest "
            "and highest value. Narrow the range to see every value."
        )
    return answer


# The raw view keeps up to four values in each of three columns per bucket.
VALUES_PER_BUCKET = 12


def _score(row: Mapping[str, Any]) -> float:
    return row.get("anomaly_score") or 0.0


class MonitorAlarms(Args):
    monitor_id: str = Field(description="Id of a monitor, as list_monitors gives it.")
    limit: int = Field(
        default=500,
        ge=1,
        le=2000,
        description="How many of the newest alarmed observations to read.",
    )


@tool(MonitorAlarms)
async def get_monitor_alarms(api: Api, args: MonitorAlarms):
    """The alarms a running monitor raised, or in shadow would have raised, in
    the shape of a test's: when each began and ended, how many results it
    spans, and its highest score against the threshold, the newest last.
    `muted` says it alerted nobody. Read the values around one with
    get_values, and compare the count per day with the test behind the
    monitor."""
    monitor_id = _segment(args.monitor_id)
    monitor = await api.get(f"/v1/monitors/{monitor_id}")
    readings = monitor.get("reading_ids") or []
    if not readings:
        raise ApiRefusal(409, "The monitor watches no reading the catalogue still has.")
    rows = await api.get(
        "/v1/evidence/chart",
        {
            "reading_id": readings,
            "monitor_id": args.monitor_id,
            "alarm": "true",
            "limit": args.limit,
        },
    )
    episodes = _runs(rows, "sequence_number", "timestamp")
    owner = {
        sequence: episode["first"]
        for episode in episodes
        for sequence in range(episode["first"], episode["last"] + 1)
    }
    peaks: dict[int, dict] = {}
    for item in rows:
        first = owner[item["sequence_number"]]
        if first not in peaks or _score(item) > _score(peaks[first]):
            peaks[first] = item
    listed = []
    for episode in episodes[-ALARMS_LISTED:]:
        peak = peaks[episode["first"]]
        listed.append(
            _public(episode)
            | {
                "score": peak.get("anomaly_score"),
                "threshold": peak.get("threshold"),
                "muted": peak.get("muted", False),
            }
        )
    answer = {
        "monitor_id": args.monitor_id,
        "shadow": monitor.get("shadow", False),
        "running_since": monitor.get("created_at"),
        "count": len(episodes),
        "listed": listed,
        "complete": len(rows) < args.limit,
    }
    if not episodes:
        answer["note"] = (
            "No alarm yet. get_monitor says whether it scores already or is "
            "still learning."
        )
    return answer


class Start(Args):
    name: str = Field(
        min_length=1, max_length=120, description="The name the monitor carries."
    )
    definition: Design = Field(description=DESIGN)
    layout: Design | None = Field(default=None, description=LAYOUT)
    bindings: dict[str, str] = Field(min_length=1, description=BINDINGS)
    idempotency_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description=(
            "Any text naming this start. Sent again, it answers with the same "
            "start, not a second monitor: use it to repeat a call whose answer "
            "you missed."
        ),
    )
    shadow: bool = Field(
        default=False,
        description=(
            "Start in shadow: it scores as any other and records the alarms it "
            "would raise as muted evidence, raising none. A key limited to "
            "shadow must set it."
        ),
    )
    rationale: MonitorRationale = Field(
        description="Why it runs, for members: one or two sentences per field."
    )
    test_run_id: str | None = Field(
        default=None,
        description=(
            "The `run_id` of the test that supports it: one that succeeded, on "
            "this very design. It stays with the monitor as its evidence."
        ),
    )


@tool(Start, changes=True, starts=True)
async def start_monitor(api: Api, args: Start):
    """Start a monitor that runs a design on its readings, without a member's
    decision. A live monitor raises alarms people act on, so start only a
    design you have tested, and propose instead where you are unsure. With
    `shadow` it alerts nobody: use that to see on live readings what a design
    would raise, then propose it with what you saw. A member takes a shadow
    monitor live. The answer is a start in progress; follow it with get_start,
    and use its `monitor_id` with get_monitor and stop_monitor. Replacing a
    running monitor stays with a member: propose that."""
    started = await api.post(
        "/v1/pipelines/apply",
        {
            "display_name": args.name,
            "definition": args.definition,
            "bindings": args.bindings,
            "idempotency_key": args.idempotency_key or uuid4().hex,
            "shadow": args.shadow,
            "rationale": args.rationale.model_dump(mode="json"),
        }
        | ({"layout": args.layout} if args.layout else {})
        | ({"test_run_id": args.test_run_id} if args.test_run_id else {}),
    )
    return _start(started)


def _start(activation: dict[str, Any]) -> dict[str, Any]:
    """A start without the id of its run inside the monitor, which no tool
    reads and which agents took for a test's `run_id`."""
    return {key: value for key, value in activation.items() if key != "run_id"}


class StartRef(Args):
    activation_id: str = Field(description="The `id` start_monitor answered with.")
    wait_seconds: int = WAIT


@tool(StartRef, starts=True)
async def get_start(api: Api, args: StartRef):
    """How a start stands: its `phase`, and once that is `succeeded` the
    monitor runs under `monitor_id`. `failed` comes with the `error` and the
    issues that stopped it."""
    path = f"/v1/pipeline-activations/{_segment(args.activation_id)}"
    return _start(
        await _settled(
            lambda: api.get(path),
            lambda state: state["phase"] in {"succeeded", "failed", "cancelled"},
            args.wait_seconds,
        )
    )


class Stop(Args):
    monitor_id: str = Field(description="Id of a shadow monitor your key started.")
    note: str = Field(
        min_length=1,
        max_length=200,
        description=(
            "Why it stops, in one or two sentences, for the members who read "
            "its history: noisy, blind, or replaced by a better design."
        ),
    )


@tool(Stop, changes=True, starts=True)
async def stop_monitor(api: Api, args: Stop):
    """Stop a shadow monitor your key started, for example one that is noisy
    or blind, and free its place and readings. Its records stay. A live
    monitor, or one somebody else started, stays with members: propose that
    instead."""
    return await api.post(
        f"/v1/monitors/{_segment(args.monitor_id)}/stop", {"note": args.note}
    )
