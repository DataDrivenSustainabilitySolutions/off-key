"""What a component may say about itself.

The card comes from the component's own `describe`, so it is the author's
claim. It is bounded, so it fits the chat, and its role must match its ports,
so a component cannot claim a role, and with it a laxer promotion policy, that
its outputs do not have.
"""

import re
from collections.abc import Mapping
from typing import Any

NAME = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
LIMITS = {"title": 120, "description": 2000, "category": 60, "version": 40}
MAX_PORTS = 16
MAX_SETTINGS = 32
MAX_PORT_TEXT = 500
MAX_CHOICES = 32
# The output types a role may give; a model may also give features, as a
# forecaster gives its forecast.
OUTPUTS = {
    "transform": {"features"},
    "model": {"score", "features"},
    "calibrator": {"p-value"},
    "rule": {"event"},
    "post-processing": {"alarm"},
}


def _named(items: Any, side: str, limit: int) -> list[str]:
    if not isinstance(items, list):
        return [f"{side} must be a list"]
    said = [] if len(items) <= limit else [f"at most {limit} {side}"]
    names = [item.get("name") for item in items if isinstance(item, Mapping)]
    if len(names) != len(items):
        said.append(f"every one of the {side} needs a name")
    said += [
        f"{side} names are lowercase letters, digits, - and _: "
        f"{str(name)[:40]!r} is not"
        for name in names
        if not isinstance(name, str) or not NAME.match(name)
    ]
    if len(set(map(str, names))) != len(names):
        said.append(f"two {side} have the same name")
    for item in items:
        text = item.get("description") if isinstance(item, Mapping) else None
        if isinstance(text, str) and len(text) > MAX_PORT_TEXT:
            said.append(f"a description of the {side} is longer than {MAX_PORT_TEXT}")
    return said


def card_problems(card: Any) -> list[str]:
    """Why a card is refused; empty when it is fine."""
    if not isinstance(card, Mapping):
        return ["the component gave no card"]
    said = [
        f"{key} is longer than {limit} characters"
        for key, limit in LIMITS.items()
        if not isinstance(card.get(key), str) or len(card[key]) > limit
    ]
    said += _named(card.get("inputs"), "inputs", MAX_PORTS)
    said += _named(card.get("outputs"), "outputs", MAX_PORTS)
    said += _named(card.get("settings"), "settings", MAX_SETTINGS)
    for setting in card.get("settings") or ():
        choice = (
            (setting.get("kind") or {}).get("choice")
            if isinstance(setting, Mapping)
            else None
        )
        options = choice.get("options") if isinstance(choice, Mapping) else None
        if isinstance(options, list) and (
            len(options) > MAX_CHOICES
            or any(len(str(option)) > 60 for option in options)
        ):
            said.append(f"a choice has more than {MAX_CHOICES} options or a long one")
    role = card.get("role")
    allowed = OUTPUTS.get(role) if isinstance(role, str) else None
    if allowed is None:
        said.append(f"{str(role)[:40]!r} is not a role")
    else:
        for port in card.get("outputs") or ():
            kind = port.get("type") if isinstance(port, Mapping) else None
            if kind not in allowed:
                said.append(
                    f"a {role} gives {' or '.join(sorted(allowed))}, "
                    f"so output {str(port.get('name'))[:40]} cannot be {kind}"
                )
    return said
