"""Calibration steps: what each takes, from the generated method catalog.

A calibration step turns the detectors' scores into what the alarm policy
decides on. The fixed split freezes after the calibration window. Every other
method keeps adapting a boundary that a target share of scores stays below;
those methods run in RADAR from ``aberrant.calibration`` and are described here
by ``calibration_catalog.json``, so the control plane imports no numerics.
"""

import json
import math
from importlib.resources import files
from typing import Annotated, Any

from pydantic import Field, create_model

from ..schemas.pipeline_versions import CALIBRATION_PREFIX, FIXED_SPLIT
from ..schemas.pipelines import MAX_CALIBRATION_WINDOW, FusionMode, PipelineModel

CALIBRATION_CATALOG: dict[str, Any] = json.loads(
    files(__package__).joinpath("calibration_catalog.json").read_text()
)
# The adapting methods by id, in the order they are offered.
CALIBRATORS: dict[str, dict[str, Any]] = {
    identifier: CALIBRATION_CATALOG["calibrators"][identifier]
    for identifier in CALIBRATION_CATALOG["order"]
}
# Methods whose boundary is a quantile of the calibration window itself: with
# too few scores for the alarm rate, it is the window's largest score.
WINDOW_QUANTILE_METHODS = frozenset({"split", "aci", "dtaci", "agaci"})
# Extreme-value methods fit their tail once the window holds this many scores;
# with fewer, their boundary is the window's quantile, as a rolling split's is.
TAIL_FIT_SCORES = 50
TAIL_FIT_METHODS = frozenset(
    method for method, spec in CALIBRATORS.items() if spec["family"] == "extreme_value"
)
EXCEEDANCE_RULE = "policy.exceedance"

Fusion = Annotated[
    FusionMode,
    Field(
        title="Combine detectors",
        description=(
            "How several detectors raise one alarm. Each score becomes a surprise "
            "against that detector's calibration scores; max follows the strongest "
            "surprise, mean their average. With one detector this has no effect."
        ),
    ),
]
AlarmRate = Annotated[
    float,
    Field(
        gt=0,
        lt=1,
        title="Target alarm rate",
        description=(
            "The share of scores above the boundary in the long run. It counts "
            "every score above the boundary, anomalies included, so it is not "
            "the false alarm rate."
        ),
    ),
]


class CalibrationParameters(PipelineModel):
    """How a calibration step combines the detectors that feed it."""

    fusion: Fusion = "max"


class ExceedanceRuleParameters(PipelineModel):
    """When scores above the calibrated boundary raise an alarm."""

    consecutive: int = Field(
        default=1,
        ge=1,
        le=1000,
        title="Exceedances in a row",
        description=(
            "Alarm once this many scores in a row are above the boundary. More "
            "than one ignores short spikes. The alarm rate then falls below the "
            "target, but not to its power: exceedances tend to come together."
        ),
    )


class FixedThresholdParameters(PipelineModel):
    """The score the design alarms at, set by hand rather than calibrated."""

    value: float = Field(
        default=1.0,
        allow_inf_nan=False,
        title="Alarm at or above",
        description=(
            "A score at or above this value raises an alarm. For a rule that "
            "scores a 0/1 flag, 1 alarms on every 1. Nothing is calibrated, so "
            "scoring starts as soon as the detector is ready."
        ),
    )


def calibrator_id(component: str) -> str | None:
    """The adapting method a calibration component runs; none for the fixed split."""
    method = component.removeprefix(CALIBRATION_PREFIX)
    return method if component != FIXED_SPLIT and method in CALIBRATORS else None


_BOUNDS = {
    "minimum": "ge",
    "exclusiveMinimum": "gt",
    "maximum": "le",
    "exclusiveMaximum": "lt",
}


def _parameter(schema: dict[str, Any]) -> tuple[type, Any]:
    kind = int if schema["type"] == "integer" else float
    return kind, Field(
        default=kind(schema["default"]),
        title=schema["title"],
        description=schema.get("description") or None,
        **{_BOUNDS[key]: value for key, value in schema.items() if key in _BOUNDS},
    )


# Defaults this product sets where the method's own suit another alarm rate.
# ACI's step of 0.01 suits a rate of 0.1; at the default rate of 0.01 one
# exceedance would send its aim below what the calibration window resolves.
PRODUCT_DEFAULTS: dict[str, dict[str, float]] = {
    "aci": {"gamma": 0.001},
    "bocpd_aci": {"gamma": 0.001},
}


def _calibrator_model(method: str) -> type[PipelineModel]:
    spec = CALIBRATORS[method]
    fields: dict[str, Any] = {"alpha": (AlarmRate, 0.01)}
    defaults = PRODUCT_DEFAULTS.get(method, {})
    fields.update(
        {
            name: _parameter(
                {**schema, "default": defaults.get(name, schema["default"])}
            )
            for name, schema in spec["parameters"]["properties"].items()
        }
    )
    fields["fusion"] = (Fusion, "max")
    name = "".join(part.title() for part in method.split("_"))
    return create_model(
        f"{name}CalibrationParameters", __base__=PipelineModel, **fields
    )


CALIBRATION_MODELS: dict[str, type[PipelineModel]] = {
    FIXED_SPLIT: CalibrationParameters,
    **{
        f"{CALIBRATION_PREFIX}{method}": _calibrator_model(method)
        for method in CALIBRATORS
    },
}


# Scores above the boundary that an automatic calibration window holds: with
# about two, as the minimum allows, a rolling window keeps a rate that is off by
# some 70 % for good; with five, by some 45 %.
AUTOMATIC_ABOVE = 5


def window_rule(method: str) -> str:
    """How a calibration method uses its window: as the quantile it sets the
    boundary at, to fit a tail beyond it, or only to start from."""
    if method in WINDOW_QUANTILE_METHODS:
        return "quantile"
    if method in TAIL_FIT_METHODS:
        return "tail"
    return "start"


def _reach(detectors: int, fusion: str) -> int:
    return detectors if detectors > 1 and fusion == "max" else 1


def minimum_window(
    method: str, alpha: float, detectors: int, fusion: str, consecutive: int = 1
) -> int:
    """The calibration observations a boundary at this alarm rate needs.

    A window of n scores puts its (1 - alpha) conformal quantile below its
    largest score only when (n + 1) * alpha >= 2. With fewer, the boundary is
    the largest score of the window: one spike lifts it for as long as the
    window holds the spike, and the monitor misses anything smaller. Several
    detectors meet as ranks in the window, whose largest value each of them
    reaches about once in n scores. An extreme-value method is such a window
    until it holds enough scores to fit its tail.

    An alarm that takes several exceedances in a row needs the window to let
    as many scores lie above its boundary, or a boundary that keeps adapting
    follows a lasting change before the alarm fires.
    """
    needed = max(math.ceil(2 * _reach(detectors, fusion) / alpha - 1e-9) - 1, 1)
    rule = window_rule(method)
    if detectors > 1 or rule == "quantile":
        base = needed
    elif rule == "tail":
        base = min(needed, TAIL_FIT_SCORES)
    else:
        base = 1
    if consecutive > 1:
        base = max(base, math.ceil(consecutive / alpha - 1e-9))
    return base


def automatic_window(
    method: str, alpha: float, detectors: int, fusion: str, consecutive: int = 1
) -> int:
    """The calibration window an automatic setting chooses: enough for about
    ``AUTOMATIC_ABOVE`` scores above the boundary, and never below the minimum.
    A tail fit reaches beyond its window, so it needs no more than its fit."""
    minimum = minimum_window(method, alpha, detectors, fusion, consecutive)
    if detectors == 1 and window_rule(method) == "tail":
        return max(minimum, TAIL_FIT_SCORES)
    above = math.ceil(AUTOMATIC_ABOVE * _reach(detectors, fusion) / alpha - 1e-9) - 1
    return min(max(minimum, above), MAX_CALIBRATION_WINDOW)
