"""Dojo datasets as the gateway, TACTIC, the web app and agents see them."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .devices import Autocorrelation, RecentValues, Season, SuggestedLag

# One dataset stays a size a single comparison run can replay quickly.
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_DATASET_POINTS = 5_000_000
MAX_DATASET_SERIES = 64
MAX_POINTS_PAGE = 10_000
MAX_DATASET_LABELS = 500
# Recorded alarms read for label suggestions, and suggestions returned.
MAX_SUGGESTION_ALARMS = 50_000
MAX_LABEL_SUGGESTIONS = 200
# Proposed labels waiting for review on one dataset.
MAX_PENDING_LABELS = 1_000
# Faults one copy of a dataset may carry, each labelled as a known problem.
MAX_FAULTS = 20
DatasetOrigin = Literal["csv", "history"]
CsvLayout = Literal["wide", "long"]
FaultKind = Literal[
    "step", "drift", "gain", "noise", "spike", "freeze", "gap", "out_of_range"
]
FAULT_KINDS: tuple[FaultKind, ...] = (
    "step",
    "drift",
    "gain",
    "noise",
    "spike",
    "freeze",
    "gap",
    "out_of_range",
)
# Kinds whose size moves the values: by `size`, or `sigmas` of the noise.
SIZED_KINDS = ("step", "drift", "gain", "spike")
# Kinds that come in and leave along an envelope.
SHAPED_KINDS = ("step", "drift", "gain")
# The values one spike fault moves at most.
MAX_SPIKES = 1000
FaultRecovery = Literal["sudden", "gradual", "none"]


class DojoModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class DatasetSeriesView(DojoModel):
    id: str
    position: int
    name: str
    unit: str | None
    reading_id: str | None = Field(
        description="Catalogue reading the series was copied from, if any."
    )
    point_count: int
    start_at: datetime | None
    end_at: datetime | None


class DatasetSummary(DojoModel):
    id: str
    name: str
    description: str
    origin: DatasetOrigin
    point_count: int
    series_count: int
    start_at: datetime | None
    end_at: datetime | None
    created_by: int | None
    created_by_agent: str | None = Field(
        default=None, description="The agent whose key made the dataset, by name."
    )
    labels_hidden: bool = Field(
        default=False,
        description="True when the dataset hides its labels from agent keys.",
    )
    created_at: datetime


class DatasetView(DatasetSummary):
    source: dict[str, Any] = Field(
        description="Provenance: the uploaded file and layout, or the copied "
        "readings and time window. A copy with faults adds `copied_from` and "
        "`faults`."
    )
    series: list[DatasetSeriesView] = Field(max_length=MAX_DATASET_SERIES)


class DatasetListPage(DojoModel):
    items: list[DatasetSummary] = Field(max_length=100)
    next_offset: int | None = None


class DatasetListQuery(DojoModel):
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    mine: bool = Field(
        default=False,
        description="Only what the caller made: a key's own, or the member's own.",
    )


class CsvImportQuery(DojoModel):
    """How to read an uploaded CSV body; every field has a usable default."""

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    filename: str | None = Field(default=None, max_length=255)
    layout: CsvLayout = Field(
        default="wide",
        description="'wide': one timestamp column and one column per series. "
        "'long': one row per value with series, timestamp and value columns.",
    )
    timestamp_column: str | None = Field(
        default=None,
        max_length=120,
        description="Defaults to the first column ('wide') or 'timestamp' ('long').",
    )
    series_column: str = Field(default="series", max_length=120)
    value_column: str = Field(default="value", max_length=120)
    delimiter: Literal[",", ";", "\t", "|"] | None = Field(
        default=None, description="Detected from the header line when omitted."
    )
    label_column: str | None = Field(
        default=None,
        max_length=120,
        description="'wide' only: a column of 0 and 1 (or false and true) "
        "that marks known anomalies. It is not stored as a series; each run of "
        "rows marked 1 becomes one label of the dataset.",
    )
    hide_labels: bool = Field(
        default=False,
        description="Hide this dataset's labels from agent keys (members only).",
    )
    request_id: UUID | None = Field(
        default=None,
        description="Send the same id again to retry a request whose answer was "
        "lost: the dataset it made is returned instead of a second copy.",
    )

    @model_validator(mode="after")
    def label_layout(self):
        if self.label_column is not None and self.layout != "wide":
            raise ValueError("A label column needs the 'wide' layout")
        return self


def _aware(value: datetime | None, name: str) -> None:
    if value is not None and value.tzinfo is None:
        raise ValueError(f"{name} needs a time zone, for example Z")


class DatasetFromHistory(DojoModel):
    """Copy recorded readings for one time window into a new dataset."""

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    reading_ids: list[str] = Field(min_length=1, max_length=MAX_DATASET_SERIES)
    start: datetime | None = Field(
        default=None,
        description="Omit to copy everything stored, from the first recorded value.",
    )
    end: datetime
    hide_labels: bool = Field(
        default=False,
        description="Hide this dataset's labels from agent keys (members only).",
    )
    request_id: UUID | None = Field(
        default=None,
        description="Send the same id again to retry a request whose answer was "
        "lost: the dataset it made is returned instead of a second copy.",
    )

    @model_validator(mode="after")
    def window(self):
        _aware(self.start, "start")
        _aware(self.end, "end")
        if self.start is not None and self.end <= self.start:
            raise ValueError("end must be after start")
        if len(set(self.reading_ids)) != len(self.reading_ids):
            raise ValueError("Each reading may appear only once")
        return self


class Fault(DojoModel):
    """A problem written into a copy of a series between two times.

    Level faults (step, drift, gain) follow one envelope: from `start_at` they
    grow over `onset_seconds` to their full size, hold until `end_at`, and
    then leave as `recovery` says. A step comes in at once, a drift over the
    whole interval unless `onset_seconds` says otherwise.
    """

    kind: FaultKind = Field(
        description="'step' adds the size, 'drift' ramps up to it, 'gain' "
        "scales the values so that a typical value moves by the size, 'noise' "
        "multiplies the short-term noise by `noise_factor`, 'spike' moves the "
        "first value or every `spike_every`-th, 'freeze' holds the last "
        "value before start_at (or `value`), 'gap' drops the values and "
        "'out_of_range' writes a value far outside anything recorded (or "
        "`value`)."
    )
    series_id: str
    with_series: list[str] = Field(
        default_factory=list,
        max_length=MAX_DATASET_SERIES,
        description="More series that get the same fault at the same time, "
        "under one label: a common-mode fault, such as every phase sagging.",
    )
    start_at: datetime
    end_at: datetime = Field(
        description="The end of the hold; a gradual recovery follows it."
    )
    size: float | None = Field(
        default=None,
        description="For step, drift, gain and spike, in the series' unit. "
        "Left out, `sigmas` of the series' short-term noise.",
    )
    sigmas: float | None = Field(
        default=None,
        description="The size in short-term noise of the series, when `size` "
        "is left out; 3 if both are.",
    )
    onset_seconds: float | None = Field(
        default=None,
        ge=0,
        description="How long a level fault takes to reach full size: 0 for "
        "a step, the whole interval for a drift by default.",
    )
    recovery: FaultRecovery = Field(
        default="sudden",
        description="How a level fault leaves after end_at: at once, "
        "gradually over `recovery_seconds`, or never, to the end of the copy.",
    )
    recovery_seconds: float | None = Field(
        default=None,
        gt=0,
        description="For a gradual recovery; left out, as long as the onset, "
        "or the interval when the onset is sudden.",
    )
    noise_factor: float | None = Field(
        default=None,
        gt=1,
        description="For 'noise': how many times the noise grows; 3 if left out.",
    )
    value: float | None = Field(
        default=None,
        description="For 'freeze', the value it is stuck at, such as 0; for "
        "'out_of_range', the value written.",
    )
    spike_every: int | None = Field(
        default=None,
        ge=1,
        description="For 'spike': move every this many values from the first, "
        f"a train of at most {MAX_SPIKES} isolated spikes; left out, only the "
        "first value.",
    )
    seed: int = Field(default=0, ge=0, description="For 'noise': its draws.")

    @model_validator(mode="after")
    def interval(self):
        _aware(self.start_at, "start_at")
        _aware(self.end_at, "end_at")
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        if (self.size is not None or self.sigmas is not None) and (
            self.kind not in SIZED_KINDS
        ):
            raise ValueError(f"A {self.kind} takes no size")
        shaped = (
            self.onset_seconds is not None
            or self.recovery != "sudden"
            or self.recovery_seconds is not None
        )
        if shaped and self.kind not in SHAPED_KINDS:
            raise ValueError(f"A {self.kind} has no onset or recovery")
        if (
            self.onset_seconds is not None
            and self.onset_seconds > (self.end_at - self.start_at).total_seconds()
        ):
            raise ValueError("onset_seconds must fit between start_at and end_at")
        if self.spike_every is not None and self.kind != "spike":
            raise ValueError("Only a spike takes spike_every")
        if self.noise_factor is not None and self.kind != "noise":
            raise ValueError("Only a noise fault takes noise_factor")
        if self.value is not None and self.kind not in ("freeze", "out_of_range"):
            raise ValueError(f"A {self.kind} takes no value")
        if self.series_id in self.with_series or len(set(self.with_series)) != len(
            self.with_series
        ):
            raise ValueError("Name each series of a fault once")
        return self


class DatasetWithFaults(DojoModel):
    """Copy a dataset with faults written in, each labelled as a known problem."""

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    faults: list[Fault] = Field(default_factory=list, max_length=MAX_FAULTS)
    end_at: datetime | None = Field(
        default=None,
        description="Drop the values after this time from the copy, so it "
        "ends a while after its faults.",
    )

    @model_validator(mode="after")
    def ending(self):
        _aware(self.end_at, "end_at")
        return self


class DatasetChange(DojoModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    labels_hidden: bool | None = Field(
        default=None,
        description="Hide or show this dataset's labels for agent keys.",
    )


class DatasetCsvExportQuery(DojoModel):
    include_labels: bool = Field(
        default=False,
        description="Append a 0/1 label column marking labelled intervals. "
        "Refused for agent keys when the dataset's labels are hidden.",
    )


class DatasetPointsQuery(DojoModel):
    after: datetime | None = Field(
        default=None, description="Return points strictly after this instant."
    )
    limit: int = Field(default=2000, ge=1, le=MAX_POINTS_PAGE)


class DatasetPoint(DojoModel):
    timestamp: datetime
    value: float


class DatasetPointsPage(DojoModel):
    items: list[DatasetPoint] = Field(max_length=MAX_POINTS_PAGE)
    next_after: datetime | None = Field(
        default=None, description="Pass as 'after' to read the next page."
    )


class SeriesShape(DojoModel):
    """A series' course in equal stretches of time: what a chart of it shows."""

    start: datetime
    bucket_seconds: float = Field(description="The time one stretch covers.")
    mean: list[float | None] = Field(
        description="Mean of each stretch; null where it holds no value."
    )
    low: list[float | None] = Field(description="Lowest value of each stretch.")
    high: list[float | None] = Field(description="Highest value of each stretch.")


class SeriesBrief(DojoModel):
    """What a series looks like over time, in a few numbers."""

    series_id: str
    name: str
    count: int = Field(description="Values in the series.")
    first: datetime | None = None
    last: datetime | None = None
    interval_seconds: float | None = Field(
        default=None, description="The usual time between two values."
    )
    values: RecentValues | None = Field(
        default=None,
        description="How the values arrive and move: gaps, spread, quantiles, "
        "noise, flat stretches and, for a state, its levels.",
    )
    level_change: float | None = Field(
        default=None,
        description="How far the level moved from the first tenth of the series "
        "to the last, in spreads. Far from 0, the series is not stationary: a "
        "detector needs the level taken out, or a model that follows it.",
    )
    labelled_shift: float | None = Field(
        default=None,
        description="Mean inside the dataset's labels minus the mean outside, in "
        "spreads. Near 0, the labels do not show in this series' level.",
    )
    shape: SeriesShape | None = None
    persistent: bool | None = Field(
        default=None,
        description="Still strongly correlated twenty steps back: the series "
        "wanders or trends.",
    )
    cycles: list[Season] = Field(
        default_factory=list, description="Repeating cycles, strongest first."
    )
    lags: list[SuggestedLag] = Field(
        default_factory=list,
        description="Lags that carry information of their own, strongest first.",
    )
    notes: list[str] = Field(default_factory=list)


class SeriesProfile(SeriesBrief):
    """What a series looks like over time, so a design can be fitted to it."""

    autocorrelation: list[Autocorrelation] = Field(
        default_factory=list,
        description=(
            "How the series relates to its own past: over its first values, "
            "where a design learns, then over the whole series on a coarser "
            "grid. Empty where too few values vary."
        ),
    )


class SeriesPair(DojoModel):
    """How two series of a dataset move together, on a shared grid of time."""

    first: str = Field(description="Series name.")
    second: str = Field(description="Series name.")
    level: float = Field(
        description="Correlation of the values, from -1 to 1. Two series that "
        "both trend correlate by chance; trust change for that."
    )
    change: float = Field(
        description="Correlation of the changes from one step to the next."
    )
    lead_seconds: float = Field(
        description="Where the changes correlate most, within five steps: "
        "positive when the first series moves before the second, 0 together."
    )
    lead_change: float = Field(description="Correlation of the changes at that lead.")


class LabelCoverage(DojoModel):
    count: int
    labelled_share: float = Field(
        description="Share of the dataset's span inside a label, from 0 to 1."
    )
    median_seconds: float = Field(description="The usual length of a label.")


class DatasetProfile(DojoModel):
    """A whole dataset at a glance: each series, how they move together, and
    where the labels lie. ``profile_series`` has one series' autocorrelation."""

    dataset_id: str
    name: str
    first: datetime | None = None
    last: datetime | None = None
    series: list[SeriesBrief]
    step_seconds: float | None = Field(
        default=None, description="The shared grid that pairs are measured on."
    )
    pairs: list[SeriesPair] = Field(
        default_factory=list,
        description="Pairs that move together (|correlation| of 0.5 or more), "
        "strongest first.",
    )
    labels: LabelCoverage | None = Field(
        default=None, description="Null where the dataset has no label."
    )
    notes: list[str] = Field(default_factory=list)


class LabelCreate(DojoModel):
    """Mark a known problem as the interval from ``start_at`` to ``end_at``."""

    start_at: datetime
    end_at: datetime
    note: str = Field(
        default="",
        max_length=500,
        description="What happened, for example 'bearing fault, replaced'.",
    )

    @model_validator(mode="after")
    def interval(self):
        _aware(self.start_at, "start_at")
        _aware(self.end_at, "end_at")
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        return self


class LabelBatch(DojoModel):
    """Add several labels at once, for example every suggestion of a dataset."""

    labels: list[LabelCreate] = Field(min_length=1, max_length=MAX_LABEL_SUGGESTIONS)


class LabelChange(DojoModel):
    start_at: datetime | None = None
    end_at: datetime | None = None
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def interval(self):
        _aware(self.start_at, "start_at")
        _aware(self.end_at, "end_at")
        return self


class LabelView(DojoModel):
    id: str
    dataset_id: str
    start_at: datetime
    end_at: datetime
    note: str
    rule: str = Field(
        default="",
        description="The rule that found it, for a label added from a pending "
        "label; empty otherwise.",
    )
    suggested_by_agent: str | None = Field(
        default=None, description="The agent that proposed it, if one did."
    )
    created_by: int | None
    created_at: datetime


class LabelList(DojoModel):
    items: list[LabelView] = Field(
        max_length=MAX_DATASET_LABELS, description="Ordered by start_at."
    )


class PendingLabelView(DojoModel):
    """A proposed label, waiting for a member to add or dismiss it."""

    id: str
    dataset_id: str
    start_at: datetime
    end_at: datetime
    note: str
    rule: str = Field(description="The condition or reasoning that found it.")
    created_by: int | None = Field(description="The member who proposed it.")
    created_by_agent: str | None = Field(description="The agent that proposed it.")
    created_at: datetime


class PendingLabelList(DojoModel):
    items: list[PendingLabelView] = Field(
        max_length=MAX_PENDING_LABELS, description="Ordered by start_at."
    )


class PendingLabelProposal(DojoModel):
    """Propose intervals as labels, for a member to review."""

    labels: list[LabelCreate] = Field(max_length=MAX_LABEL_SUGGESTIONS)
    rule: str = Field(
        default="",
        max_length=500,
        description="How the intervals were chosen, for example 'speed above "
        "3000 while the temperature rose'. Members read it when they review.",
    )
    replace: bool = Field(
        default=False,
        description="Dismiss your own pending labels on the dataset first.",
    )


class LabelRule(DojoModel):
    """Propose a label for every interval where a condition holds."""

    condition: str = Field(
        min_length=1,
        max_length=512,  # the formula parser's limit
        description="A condition over the dataset's series by name, as a Gate "
        "step writes it: `speed > 3000 and temperature > 80`. Write a name that "
        "is not a plain word between backticks. Each series keeps its last value "
        "until its next one.",
    )
    min_duration_seconds: float = Field(
        default=0,
        ge=0,
        le=365 * 86400,
        description="Leave out intervals shorter than this.",
    )
    merge_gap_seconds: float = Field(
        default=0,
        ge=0,
        le=7 * 86400,
        description="Join intervals less than this far apart, before the "
        "shortest are left out.",
    )
    note: str = Field(default="", max_length=500)
    replace: bool = Field(
        default=False,
        description="Dismiss your own pending labels on the dataset first.",
    )


class PendingLabelsMade(DojoModel):
    items: list[PendingLabelView] = Field(
        max_length=MAX_LABEL_SUGGESTIONS, description="The new pending labels."
    )
    skipped: int = Field(description="Intervals left out because they overlap a label.")
    truncated: bool = Field(
        description="The condition held in more intervals than are proposed; "
        "the earliest are kept."
    )
    replaced: int = Field(description="Your earlier pending labels dismissed.")


class PendingLabelChoice(DojoModel):
    """Add a pending label, optionally changed first."""

    id: str
    start_at: datetime | None = None
    end_at: datetime | None = None
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def interval(self):
        _aware(self.start_at, "start_at")
        _aware(self.end_at, "end_at")
        return self


class PendingLabelAccept(DojoModel):
    items: list[PendingLabelChoice] = Field(
        min_length=1, max_length=MAX_LABEL_SUGGESTIONS
    )


class PendingLabelDismiss(DojoModel):
    ids: list[str] = Field(min_length=1, max_length=MAX_PENDING_LABELS)


class LabelSuggestionQuery(DojoModel):
    gap_seconds: float = Field(
        default=600.0,
        ge=0,
        le=7 * 86400,
        description="Recorded alarms closer together than this form one suggestion.",
    )


class LabelSuggestion(DojoModel):
    """Recorded alarms of live monitors that could mark a known problem."""

    start_at: datetime = Field(description="The first alarm of the episode.")
    end_at: datetime = Field(
        description="The last alarm, or one second after a lone alarm, so the "
        "interval can become a label as it is."
    )
    alarm_count: int
    monitor_ids: list[str] = Field(
        description="Monitors that raised the alarms; empty for alarms "
        "recorded without one."
    )
    reading_ids: list[str] = Field(
        description="The dataset's catalogue readings the alarms were about."
    )


class LabelSuggestionList(DojoModel):
    """Alarms that live monitors recorded on the readings a dataset was copied
    from, inside its time span, grouped into episodes. Empty for uploads."""

    items: list[LabelSuggestion] = Field(
        max_length=MAX_LABEL_SUGGESTIONS, description="Ordered by start_at."
    )
    truncated: bool = Field(
        description="More alarms or episodes were recorded than are suggested; "
        "the earliest are returned."
    )


MAX_DELETION = 100


class DojoDeletion(DojoModel):
    """Datasets deleted in one request, which counts as one write.

    Each dataset is deleted on its own: one refused item leaves the others
    deleted and is named in the answer.
    """

    dataset_ids: list[str] = Field(default_factory=list, max_length=MAX_DELETION)


class DeletionRefusal(DojoModel):
    kind: Literal["dataset"]
    id: str
    reason: str


class DojoDeletionResult(DojoModel):
    deleted: int
    refused: list[DeletionRefusal]
