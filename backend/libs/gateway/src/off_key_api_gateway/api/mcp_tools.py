"""What an agent can do here, as MCP tools.

A tool is a name, what it is for, its arguments and one or two calls to the
gateway's own routes. It adds no rule of its own: the route decides what the
key may do and answers in the API's words, and a tool that reshapes an answer
does so only to spare the agent what it already holds.
"""

import inspect
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from statistics import median
from types import FunctionType
from typing import Any, Literal
from urllib.parse import quote

import anyio
import httpx2
from off_key_core.schemas.agents import AgentProfile
from off_key_core.schemas.conversations import Reference
from off_key_core.utils.timestamps import parse_utc_timestamp
from pydantic import BaseModel, ConfigDict, Field, model_validator

INSTRUCTIONS = """\
You help members understand and watch the readings of this installation: \
answer what they ask about readings and alarms, write or compose WebAssembly \
detection components, replay them on recorded history, and start live or \
shadow monitors.

A monitor runs a pinned `aberration.graph/1` component graph: inputs bound to \
recorded readings, wired through compiled WebAssembly components to alarm or \
event outputs.

A usual session:
0. get_access says what your key may do and whether a monitor has room to \
start now. get_system_health gives a one-call overview of active/unhealthy \
monitors, silent devices, components waiting for review, and recent alarms.
1. list_devices and list_readings show what can be monitored. profile_reading \
says what a reading looks like (cadence, gaps, range, seasonality, \
autocorrelation), and get_values shows its values over a time range. Only \
live monitors hold a reading exclusively; shadow monitors share readings with \
live monitors and with each other.
2. read_library lists compiled components and their stage (draft, tested, \
reviewed, live), cards, ports, and settings. Pass `component_id` to read one \
version's source, card, replays, and promotions. Pass `host_models=true` to \
inspect host-backed models, their pinned `sha256:` digests, and inference \
service readiness: `timestral-forecaster@0.1.0` for per-feature forecasting \
(`score`, `residual`, `expected`, plus forward forecast bands) and \
`window-scorer@0.1.0` for joint multivariate sliding-window scoring \
(`multivariate/pca-reconstruction`, `multivariate/mahalanobis-distance`, with \
per-sensor attribution). Call `download_host_model` if a pretrained checkpoint \
reports `not_downloaded` before replaying. list_saved_graphs, get_saved_graph, \
and save_graph read and persist reusable `aberration.graph/1` graphs shared \
with members in the composer.
3. Writing a component: read get_component_template first for the Rust \
template, WIT contract, and host rules. write_component adds a draft and \
compiles it in a sealed sandbox in about a second; versions are immutable, so \
fix what `build_log` says in the next version with the latest id as \
`parent_id`.
4. Testing a component or graph:
   - replay_component replays recorded values of a reading through a single \
component; a passing replay moves a draft to `tested`.
   - replay_graph replays a full multi-node `aberration.graph/1` graph over \
live history (`days`) or a Dojo dataset (`dataset_id`). Pass `faults` to \
inject synthetic faults into a labelled dataset copy and get precision, \
recall, and detection delay in `label_evaluation` (plus `peak_attributions` \
and per-firing `attributions` for multivariate models).
5. Promoting and starting a monitor:
   - request_component_review hands a `tested` component to the promotion \
policy for `shadow` or `live` monitors.
   - start_component_graph_monitor starts a pinned `aberration.graph/1` \
monitor in `shadow` (accepts `tested` components, records alarms without \
alerting members, shares readings) or `live` (requires `reviewed`/`live` \
components).
6. Inspecting and stopping monitors: list_monitors shows every monitor (with \
`mine` on those your key started), get_monitor shows details (including its \
pinned `component_graph` when present), get_monitor_alarms lists the alarms \
it raised (or in shadow would have raised) along with per-sensor \
`attributions` for multivariate monitors so you can explain which sensors \
drove an anomaly, and find_alarms searches across monitors. Stop a noisy or \
blind shadow monitor your key started with stop_monitor. Live monitors stay \
with members.
7. Datasets and labelling: get_dataset lists or inspects Dojo datasets, \
get_dataset_values reads their points, profile_series profiles every series \
at once, propose_labels suggests anomaly intervals for member review, and \
delete_mine deletes Dojo datasets your key created once they are no longer \
needed.

Silence detection: a running monitor raises a `silence` alarm automatically \
when a bound reading stays quiet past its usual cadence, and \
get_monitor_alarms lists it.

Chats: a member may ask you anything about their data in the web app, or talk \
a new monitor through with you. Look before you answer: use get_system_health \
or read the readings, monitors, datasets, saved graphs, values, and alarms \
the question is about, and report what you saw with times and numbers. \
list_conversations shows the ones you answer (`waiting` where the member \
wrote last); read_conversation reads one (including structured `references` \
parts), and reply_to_conversation answers it in short plain sentences, \
attaching readings, structured `references` (monitors, datasets, graphs, \
components, devices), component/replay cards, or `choices` when the member \
has to decide.\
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

    async def put(self, path: str, body: Mapping[str, Any] | None = None) -> Any:
        return _answered(await self._client.put(path, json=body, headers=self._headers))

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
    """What this key may do and how many monitors are currently running."""
    running = await api.get("/v1/monitors", {"active": True})
    shadow = sum(1 for item in running if item.get("shadow"))
    return {
        "key": api.agent.name,
        "starts": api.agent.starts.value,
        "may": _MAY[api.agent.starts],
        "monitors": {
            "running": len(running),
            "live": len(running) - shadow,
            "shadow": shadow,
        },
    }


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


class GraphReplayArgs(Args):
    graph: dict[str, Any] = Field(description="Pinned aberration.graph/1 document.")
    bindings: dict[str, list[str]] = Field(
        min_length=1,
        description=(
            "Map each graph input id to reading id(s) (or Dojo series names/ids "
            "when dataset_id is set)."
        ),
    )
    dataset_id: str | None = Field(
        default=None,
        description=(
            "Optional Dojo dataset id to replay against instead of live telemetry "
            "history; `days` is then not used."
        ),
    )
    days: int = Field(
        default=7,
        ge=1,
        le=14,
        description="Days of recorded values to replay when dataset_id is omitted.",
    )
    max_stale_ms: int | None = Field(
        default=None,
        ge=0,
        le=86_400_000,
        description=(
            "Hold each input's latest fresh value across ticks up to this many ms."
        ),
    )
    name: str = Field(
        default="Graph replay by an agent",
        min_length=1,
        max_length=100,
        description="Dataset name used when `faults` creates a labelled copy.",
    )
    faults: list[InjectedFault] = Field(
        default_factory=list,
        max_length=20,
        description=(
            "Inject synthetic faults into a labelled Dojo dataset copy before "
            "replaying, so `label_evaluation` scores precision, recall and delay."
        ),
    )


@tool(GraphReplayArgs, changes=True)
async def replay_graph(api: Api, args: GraphReplayArgs):
    """Replay a pinned multi-node `aberration.graph/1` component graph over
    recorded telemetry or a Dojo dataset. Pass `faults` to inject synthetic
    faults into a labelled dataset copy and score precision, recall, and
    detection delay in `label_evaluation`."""
    dataset_id = args.dataset_id
    if args.faults:
        if dataset_id:
            dataset = await api.get(f"/v1/dojo/datasets/{_segment(dataset_id)}")
        else:
            now = datetime.now(UTC)
            reading_ids = sorted(
                {ref for refs in args.bindings.values() for ref in refs}
            )
            dataset = await api.post(
                "/v1/dojo/datasets/history",
                {
                    "name": f"{args.name} · last {args.days} days",
                    "reading_ids": reading_ids,
                    "start": (now - timedelta(days=args.days)).isoformat(),
                    "end": now.isoformat(),
                },
            )
        series = _bound(dataset)
        dataset = await _with_faults(api, dataset, series, args)
        dataset_id = dataset["id"]
    payload: dict[str, Any] = {
        "graph": args.graph,
        "bindings": args.bindings,
        "days": args.days,
    }
    if dataset_id is not None:
        payload["dataset_id"] = dataset_id
    if args.max_stale_ms is not None:
        payload["max_stale_ms"] = args.max_stale_ms
    return await api.post("/v1/components/replay-graph", payload)


def _bound(dataset: Mapping[str, Any]) -> dict[str, str]:
    """A dataset's series by the reading they were copied from and by name."""
    named = {item["name"]: item["id"] for item in dataset["series"]}
    return named | {
        item["reading_id"]: item["id"]
        for item in dataset["series"]
        if item.get("reading_id")
    }


async def _with_faults(
    api: Api, dataset: dict, series: dict, args: GraphReplayArgs
) -> dict:
    """A copy of the dataset with the faults written in and labelled."""
    named = {name for item in args.faults for name in (item.reading, *item.also)}
    unknown = sorted(named - series.keys())
    if unknown:
        raise ApiRefusal(
            422, f"Faults name readings the replay does not bind: {', '.join(unknown)}"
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


class Mine(Args):
    dataset_id: str = Field(description="Id of a Dojo dataset your key created.")


@tool(Mine, deletes=True)
async def delete_mine(api: Api, args: Mine):
    """Delete a Dojo dataset your key made once it is no longer needed."""
    await api.delete(f"/v1/dojo/datasets/{_segment(args.dataset_id)}")
    return {"deleted": {"dataset_id": args.dataset_id}}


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
            "datasets": [
                {
                    **{key: item[key] for key in keys},
                    "labels_hidden": bool(item.get("labels_hidden", False)),
                }
                for item in page["items"]
            ]
        }
    path = f"/v1/dojo/datasets/{_segment(args.dataset_id)}"
    dataset = await api.get(path)
    keys = ("id", "start_at", "end_at", "note", "rule")
    labels = (await api.get(f"{path}/labels"))["items"]
    return {
        "id": dataset["id"],
        "name": dataset["name"],
        "labels_hidden": dataset.get("labels_hidden", False),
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
    doing, who started it, the rationale they gave, the pinned component graph
    if it is a component-graph monitor, and every start and stop since."""
    monitor = await api.get(f"/v1/monitors/{_segment(args.monitor_id)}")
    origin = monitor.get("origin")
    result: dict[str, Any] = {
        **_monitor(monitor),
        "status": monitor.get("operational_status") or {},
        "mine": _mine(monitor, api.agent.name),
        "origin": origin,
    }
    component_graph = (monitor.get("configuration") or {}).get("component_graph")
    if isinstance(component_graph, dict):
        result["component_graph"] = component_graph
    return result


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


ALARMS_LISTED = 20
SEQUENCES = {"first", "last"}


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


def _primary_attributions(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Sorted per-sensor attributions from the highest-scoring attributed detector."""
    detectors = row.get("detector_results")
    if not isinstance(detectors, list):
        return []
    best_score = -math.inf
    best_items: list[dict[str, Any]] = []
    for detector in detectors:
        if not isinstance(detector, Mapping):
            continue
        raw_attrs = detector.get("attributions")
        if not isinstance(raw_attrs, list) or not raw_attrs:
            continue
        raw_score = detector.get("score")
        score = (
            float(raw_score)
            if isinstance(raw_score, int | float) and not isinstance(raw_score, bool)
            else -math.inf
        )
        items = [
            {
                "target": item["target"],
                "score": item["score"],
                "share": item["share"],
            }
            for item in raw_attrs
            if isinstance(item, Mapping)
            and isinstance(item.get("target"), str)
            and isinstance(item.get("score"), int | float)
            and not isinstance(item.get("score"), bool)
            and isinstance(item.get("share"), int | float)
            and not isinstance(item.get("share"), bool)
        ]
        if items and (not best_items or score > best_score):
            best_score = score
            best_items = sorted(
                items,
                key=lambda entry: (-float(entry["share"]), -float(entry["score"])),
            )
    return best_items


@tool(MonitorAlarms)
async def get_monitor_alarms(api: Api, args: MonitorAlarms):
    """The alarms a running monitor raised, or in shadow would have raised, in
    the shape of a test's: when each began and ended, how many results it
    spans, its highest score against the threshold, and per-sensor
    `attributions` for multivariate models, the newest last. `muted` says it
    alerted nobody. Read the values around one with get_values, and compare
    the count per day with the test behind the monitor."""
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
        entry = _public(episode) | {
            "score": peak.get("anomaly_score"),
            "threshold": peak.get("threshold"),
            "muted": peak.get("muted", False),
        }
        attributions = _primary_attributions(peak)
        if attributions:
            entry["attributions"] = attributions
        listed.append(entry)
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


ALARMS_FOUND = 50


class Alarms(Args):
    since: datetime | None = None
    reading_ids: list[str] | None = None


@tool(Alarms)
async def find_alarms(api: Api, args: Alarms):
    """The newest 50 alarms; `count` is every match."""
    query = args.model_dump(mode="json", exclude_none=True)
    page = await api.post("/v1/alarms/query", query | {"limit": ALARMS_FOUND})
    return {
        "count": page["summary"]["count"],
        "devices": page["summary"]["devices"],
        "listed": [
            {
                "time": item["timestamp"],
                "device": item.get("device_label"),
                "readings": item.get("reading_labels") or {},
                "kind": item["alarm_type"],
                "value": item["value"],
                "value_type": item.get("value_type"),
                "monitor_id": item.get("monitor_id"),
            }
            for item in page["items"]
        ],
        "complete": page.get("next") is None,
    }


class ConversationRef(Args):
    conversation_id: str = Field(description="The `id` list_conversations gave.")
    after: int | None = Field(
        default=None, description="Only messages newer than this message `id`."
    )


@tool(Nothing)
async def list_conversations(api: Api, args: Nothing):
    """The conversations you answer, newest first. `state` is `waiting` where
    the member wrote last and waits for you."""
    return await api.get("/v1/conversations")


@tool(ConversationRef)
async def read_conversation(api: Api, args: ConversationRef):
    """A conversation and its messages, oldest first: what the member asked,
    and the readings, designs, tests and proposals shown so far."""
    params = {"after": args.after} if args.after is not None else None
    return await api.get(f"/v1/conversations/{_segment(args.conversation_id)}", params)


class Choices(Args):
    question: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(
        min_length=2, max_length=6, description="Short answers the member taps."
    )


class Reply(Args):
    conversation_id: str = Field(description="The conversation to answer.")
    text: str = Field(
        min_length=1, max_length=20_000, description="What you say, in Markdown."
    )
    reading_ids: list[str] | None = Field(
        default=None, description="Readings to show as chips beside the text."
    )
    references: list[Reference] | None = Field(
        default=None,
        max_length=32,
        description=(
            "App items (monitors, datasets, graphs, components, devices, "
            "alarms) to show as clickable chips beside the text."
        ),
    )
    layout: dict[str, Any] | None = Field(
        default=None, description="Optional composer node positions for `graph`."
    )
    design_name: str | None = Field(default=None, max_length=120)
    component_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="A component to show, as write_component answered.",
    )
    replay_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="A replay of that component to show, as replay_component "
        "answered: where it fired and fuel per tick.",
    )
    graph: dict[str, Any] | None = Field(
        default=None,
        description=(
            "An aberration.graph/1 component graph to render as an interactive "
            "DAG card inline in the conversation."
        ),
    )
    saved_graph_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Saved graph id for `graph`, if persisted with save_graph.",
    )
    graph_bindings: dict[str, list[str]] | None = Field(
        default=None,
        description="Reading IDs bound per input of `graph`.",
    )
    graph_replay: dict[str, Any] | None = Field(
        default=None,
        description="Optional replay_graph summary to show on the graph card.",
    )
    choices: Choices | None = Field(
        default=None, description="A question for the member, with answers to tap."
    )

    @model_validator(mode="after")
    def _replay_names_component(self) -> "Reply":
        if self.replay_id and not self.component_id:
            raise ValueError("A replay_id needs the component_id it replayed.")
        return self


def component_parts(
    card: str | None, replay: tuple[str, str] | None
) -> list[dict[str, Any]]:
    """A component's card, then a replay of it or of another version."""
    parts: list[dict[str, Any]] = []
    if card:
        parts.append({"type": "component", "component_id": card})
    if replay:
        component, replay_id = replay
        parts.append(
            {"type": "replay", "component_id": component, "replay_id": replay_id}
        )
    return parts


def reply_parts(args: Reply) -> list[dict[str, Any]]:
    """The message parts a reply sends, in the order the app shows them."""
    parts: list[dict[str, Any]] = [{"type": "text", "text": args.text}]
    if args.reading_ids:
        parts.append({"type": "readings", "reading_ids": args.reading_ids})
    if args.references:
        parts.append(
            {
                "type": "references",
                "references": [
                    item.model_dump(exclude_none=True) for item in args.references
                ],
            }
        )
    if args.graph is not None:
        graph_extras = {
            "saved_graph_id": args.saved_graph_id,
            "name": args.design_name,
            "layout": args.layout,
            "bindings": args.graph_bindings,
            "replay": args.graph_replay,
        }
        parts.append(
            {"type": "graph", "graph": args.graph}
            | {key: value for key, value in graph_extras.items() if value is not None}
        )
    parts += component_parts(
        args.component_id,
        (args.component_id, args.replay_id)
        if args.component_id and args.replay_id
        else None,
    )
    if args.choices is not None:
        parts.append({"type": "choices", **args.choices.model_dump()})
    return parts


@tool(Reply, changes=True)
async def reply_to_conversation(api: Api, args: Reply):
    """Answer a member in a conversation, with the readings, references, graph,
    component, replay or question they should see beside your text."""
    return await api.post(
        f"/v1/conversations/{_segment(args.conversation_id)}/messages",
        {"parts": reply_parts(args)},
    )


class LibraryRef(Args):
    component_id: str | None = Field(
        default=None, description="Read this version; left out, list the library."
    )
    name: str | None = Field(default=None, description="List only this name.")
    host_models: bool = Field(
        default=False,
        description=(
            "List host-backed models (timestral-forecaster@0.1.0, window-scorer@0.1.0) "
            "with pinned digests, capabilities, and inference service status."
        ),
    )


@tool(LibraryRef)
async def read_library(api: Api, args: LibraryRef):
    """The component library, newest first, with each version's stage: draft,
    tested, reviewed or live. With component_id, one version: card, source, diff,
    replays and promotions. With host_models=true, list host-backed models
    (Timestral forecaster and multivariate window scorer) and service readiness."""
    if args.host_models:
        return await api.get("/v1/components/host-models")
    if args.component_id:
        return await api.get(f"/v1/components/{_segment(args.component_id)}")
    params = _sent(args)
    params.pop("host_models", None)
    return await api.get("/v1/components", params)


class HostModelDownloadArgs(Args):
    model: str = Field(
        min_length=1,
        max_length=200,
        description=(
            "Model id from read_library(host_models=true), e.g. mistralai/Timestral-5M."
        ),
    )


@tool(HostModelDownloadArgs, changes=True)
async def download_host_model(api: Api, args: HostModelDownloadArgs):
    """Ask the model inference service to start downloading weights for one
    host-backed checkpoint (returns immediately with download status)."""
    return await api.post("/v1/components/host-models/download", {"model": args.model})


@tool(Nothing)
async def get_component_template(api: Api, args: Nothing):
    """A src/lib.rs to start a component from, the WIT contract and the rules
    a component meets. Read it before write_component."""
    return await api.get("/v1/components/template")


class WriteComponent(Args):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$", description="e.g. drift-rule")
    source: str = Field(min_length=1, max_length=200_000, description="src/lib.rs")
    parent_id: str | None = Field(
        default=None, description="For a new version: the latest version's id."
    )
    conversation_id: str | None = None


@tool(WriteComponent, changes=True)
async def write_component(api: Api, args: WriteComponent):
    """Add a Rust component to the library as a draft, a version that never
    changes, and compile it in the sealed sandbox. Fix what `build_log` says
    and write the next version."""
    written = await api.post("/v1/components", _sent(args))
    built = await api.post(f"/v1/components/{_segment(written['id'])}/build")
    return {key: written[key] for key in ("id", "name", "version", "stage")} | built


class ReplayArgs(Args):
    component_id: str
    reading_id: str | None = Field(default=None, description="For its one input.")
    bindings: dict[str, str] | None = Field(
        default=None, description="Or: input port to reading id."
    )
    days: int = Field(default=7, ge=1, le=14)
    settings: dict[str, Any] | None = None


@tool(ReplayArgs, changes=True)
async def replay_component(api: Api, args: ReplayArgs):
    """Replay recorded values through a component: where it fired, its outputs
    and fuel per tick, or the tick it failed at. One that runs every tick is
    tested. Show it to the member by replying with its `id` as replay_id and
    the component's id as component_id."""
    body = _sent(args)
    body.pop("component_id")
    return await api.post(f"/v1/components/{_segment(args.component_id)}/replays", body)


class ReviewArgs(Args):
    component_id: str
    target: Literal["shadow", "live"]
    note: str | None = Field(default=None, max_length=2000)


@tool(ReviewArgs, changes=True)
async def request_component_review(api: Api, args: ReviewArgs):
    """Hand a tested component to the promotion policy for shadow or live
    monitors; `level` says who decides and `state` whether it waits."""
    body = _sent(args)
    body.pop("component_id")
    return await api.post(f"/v1/components/{_segment(args.component_id)}/reviews", body)


class SavedGraphRef(Args):
    graph_id: str = Field(
        description="Id of a saved graph, as list_saved_graphs gives it."
    )


class SaveGraphArgs(Args):
    name: str = Field(min_length=1, max_length=120, description="Graph display name.")
    graph: dict[str, Any] = Field(description="aberration.graph/1 document.")
    description: str | None = Field(default=None, max_length=1000)
    layout: dict[str, Any] | None = Field(
        default=None, description="Optional composer node positions."
    )
    graph_id: str | None = Field(
        default=None,
        description=(
            "Pass an existing saved graph id to update it instead of creating one."
        ),
    )


@tool(Nothing)
async def list_saved_graphs(api: Api, args: Nothing):
    """Saved component graphs in the workspace, newest updated first."""
    return await api.get("/v1/components/graphs")


@tool(SavedGraphRef)
async def get_saved_graph(api: Api, args: SavedGraphRef):
    """Read one saved component graph (`aberration.graph/1`) and its layout."""
    return await api.get(f"/v1/components/graphs/{_segment(args.graph_id)}")


@tool(SaveGraphArgs, changes=True)
async def save_graph(api: Api, args: SaveGraphArgs):
    """Save or update a reusable `aberration.graph/1` graph shared with
    members in Designs."""
    body: dict[str, Any] = {"name": args.name, "graph": args.graph}
    if args.description is not None:
        body["description"] = args.description
    if args.layout is not None:
        body["layout"] = args.layout
    if args.graph_id:
        return await api.put(f"/v1/components/graphs/{_segment(args.graph_id)}", body)
    return await api.post("/v1/components/graphs", body)


class HealthQuery(Args):
    hours: int = Field(
        default=24,
        ge=1,
        le=168,
        description="How many hours back to count recent alarms (default 24).",
    )


def _monitor_problem(monitor: Mapping[str, Any]) -> str | None:
    status = monitor.get("operational_status") or {}
    stage = status.get("stage")
    if stage == "failed":
        return str(status.get("error") or status.get("detail") or "failed")
    if status.get("is_stale"):
        return "stale status report"
    activity = status.get("activity") or {}
    if activity.get("inputs_stalled"):
        return "inputs stalled"
    if activity.get("inference_stalled"):
        return "inference stalled"
    if activity.get("persistence_stalled"):
        return "persistence stalled"
    if stage == "degraded":
        return str(status.get("detail") or "degraded")
    return None


@tool(HealthQuery)
async def get_system_health(api: Api, args: HealthQuery):
    """A one-call snapshot of what needs attention right now: active and
    unhealthy monitors, inactive devices, built components still awaiting
    review, and recent alarms."""
    since = (datetime.now(UTC) - timedelta(hours=args.hours)).isoformat()
    monitors = await api.get("/v1/monitors", {"active": True})
    devices = await api.get("/v1/devices")
    alarms_page = await api.post("/v1/alarms/query", {"since": since, "limit": 10})

    unhealthy: list[dict[str, Any]] = []
    shadow_monitors: list[dict[str, Any]] = []
    for item in monitors:
        problem = _monitor_problem(item)
        if problem:
            unhealthy.append(
                {
                    "id": item["id"],
                    "name": item.get("display_name") or item["id"],
                    "shadow": bool(item.get("shadow")),
                    "problem": problem,
                }
            )
        if item.get("shadow"):
            shadow_monitors.append(
                {
                    "id": item["id"],
                    "name": item.get("display_name") or item["id"],
                    "reading_ids": item.get("reading_ids") or [],
                }
            )

    inactive_devices = [
        {"id": item["id"], "label": item.get("label") or item["id"]}
        for item in devices
        if item.get("online") is False
    ]

    tested_components: list[dict[str, Any]] = []
    saved_graph_count: int | None = None
    try:
        components = await api.get("/v1/components")
        tested_components = [
            {
                "id": item["id"],
                "name": item["name"],
                "version": item["version"],
                "title": item.get("title"),
            }
            for item in components
            if item.get("build_state") == "built" and item.get("stage") == "tested"
        ][:20]
    except ApiRefusal:
        pass
    try:
        graphs = await api.get("/v1/components/graphs")
        saved_graph_count = len(graphs)
    except ApiRefusal:
        pass

    return {
        "window_hours": args.hours,
        "monitors": {
            "active": len(monitors),
            "live": len(monitors) - len(shadow_monitors),
            "shadow": len(shadow_monitors),
            "unhealthy": unhealthy,
            "shadow_list": shadow_monitors[:15],
        },
        "devices": {
            "total": len(devices),
            "active": len(devices) - len(inactive_devices),
            "inactive": inactive_devices[:20],
        },
        "recent_alarms": {
            "count": alarms_page["summary"]["count"],
            "devices": alarms_page["summary"]["devices"],
            "latest": [
                {
                    "time": item["timestamp"],
                    "device": item.get("device_label"),
                    "kind": item["alarm_type"],
                    "monitor_id": item.get("monitor_id"),
                }
                for item in alarms_page["items"][:10]
            ],
        },
        "components_tested_not_reviewed": tested_components,
        "saved_graphs": saved_graph_count,
    }


class ComponentGraphStart(Args):
    name: str = Field(min_length=1, max_length=120, description="Monitor name.")
    graph: dict[str, Any] = Field(description="Pinned aberration.graph/1 document.")
    bindings: dict[str, list[str]] = Field(
        min_length=1, description="Reading IDs per graph input ID."
    )
    max_stale_ms: int | None = Field(
        default=None, ge=0, le=86_400_000, description="Hold-last stale limit in ms."
    )
    shadow: bool = Field(
        default=True,
        description="Shadow records without alarms and allows 'tested' components.",
    )


@tool(ComponentGraphStart, changes=True, starts=True)
async def start_component_graph_monitor(api: Api, args: ComponentGraphStart):
    """Start a live or shadow RADAR monitor from a pinned `aberration.graph/1`
    component graph."""
    payload: dict[str, Any] = {
        "display_name": args.name,
        "graph": args.graph,
        "bindings": args.bindings,
        "shadow": args.shadow,
    }
    if args.max_stale_ms is not None:
        payload["max_stale_ms"] = args.max_stale_ms
    return await api.post("/v1/monitors/component-graph", payload)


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
