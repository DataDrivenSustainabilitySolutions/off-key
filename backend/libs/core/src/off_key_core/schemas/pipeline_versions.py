"""How the steps of a monitoring design learn, and the lane that follows.

A design has no lane of its own. Each learned step says how it learns; the
lane is what all of them share.
"""

from typing import Any, Literal

Learning = Literal["none", "batch", "online", "pretrained"]
Strategy = Literal["static_baseline", "adaptive_stream"]
CALIBRATION_PREFIX = "calibrate."
FIXED_SPLIT = f"{CALIBRATION_PREFIX}fixed_split"

# A rule detector learns nothing: the value of the one feature it reads is its
# score. It scores every observation as it arrives, as an online detector does.
RULE_DETECTOR = "rule.score"
# A policy that needs no calibration step: the design sets its threshold.
FIXED_THRESHOLD = "policy.threshold"
# A pretrained step scores and then takes in every observation, as an online
# one does, so both run in the adaptive lane.
_STRATEGY_BY_LEARNING: dict[str, Strategy] = {
    "batch": "static_baseline",
    "online": "adaptive_stream",
    "pretrained": "adaptive_stream",
}


def component_learning(component: str) -> Learning:
    """How a component learns, from its identity alone."""
    if component.startswith("detector:"):
        from ..models.static import STATIC_MODELS

        return (
            "batch"
            if component.removeprefix("detector:") in STATIC_MODELS
            else "online"
        )
    if component.startswith("static."):
        return "batch"
    if component.startswith("adaptive."):
        return "online"
    if component.startswith("forecast."):
        return "pretrained"
    return "none"


def streams(component: str) -> bool:
    """Whether a detector scores every observation as it arrives: it learns
    there, is pretrained or follows a rule."""
    return component == RULE_DETECTOR or component_learning(component) in (
        "online",
        "pretrained",
    )


def learning_modes(nodes: list[dict[str, Any]]) -> set[Learning]:
    """The ways the learned steps of a design learn."""
    modes = {component_learning(str(node.get("component", ""))) for node in nodes}
    modes.discard("none")
    return modes


def derived_strategy(nodes: list[dict[str, Any]]) -> Strategy | None:
    """Today's lane of a design whose learned steps all learn the same way."""
    lanes = {_STRATEGY_BY_LEARNING[mode] for mode in learning_modes(nodes)}
    # A rule detector learns nothing and still runs in the adaptive lane.
    if any(node.get("component") == RULE_DETECTOR for node in nodes):
        lanes.add("adaptive_stream")
    return next(iter(lanes)) if len(lanes) == 1 else None
