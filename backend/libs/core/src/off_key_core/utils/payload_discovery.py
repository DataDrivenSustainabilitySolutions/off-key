"""Bounded RFC 6901 JSON Pointer field discovery for MQTT and HTTP payloads."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Literal

from .payload_decode import _NUMBER_TEXT, MAX_PAYLOAD_BYTES, MAX_TEXT_LENGTH

DiscoveredValueType = Literal["number", "boolean", "text"]


@dataclass(frozen=True)
class DiscoveredField:
    """One scalar field discovered inside a telemetry payload."""

    payload_pointer: str | None
    value_type: DiscoveredValueType
    sample_value: float | bool | str


def escape_pointer_segment(segment: str) -> str:
    """RFC 6901 escaping: '~' -> '~0', '/' -> '~1'."""
    return segment.replace("~", "~0").replace("/", "~1")


def _classify_scalar(
    value: object,
) -> tuple[DiscoveredValueType, float | bool | str] | None:
    if isinstance(value, bool):
        return "boolean", value
    if isinstance(value, (int, float)):
        numeric = float(value)
        return ("number", numeric) if math.isfinite(numeric) else None
    if isinstance(value, str):
        return _classify_text(value)
    return None


def _classify_text(
    value: str,
) -> tuple[DiscoveredValueType, float | bool | str] | None:
    if "\x00" in value:
        return None
    stripped = value.strip(" ")
    if stripped and _NUMBER_TEXT.fullmatch(stripped):
        try:
            numeric = float(stripped)
        except ValueError:
            numeric = float("nan")
        if math.isfinite(numeric):
            return "number", numeric
    if len(value) > MAX_TEXT_LENGTH or len(value.encode("utf-8")) > MAX_TEXT_LENGTH * 4:
        return "text", value[:MAX_TEXT_LENGTH]
    return "text", value


class _JsonFieldWalker:
    def __init__(self, *, max_depth: int, max_fields: int, max_array_items: int):
        self.max_depth = max_depth
        self.max_fields = max_fields
        self.max_array_items = max_array_items
        self.fields: list[DiscoveredField] = []
        self.truncated = False

    def walk(self, node: object, pointer: str, depth: int) -> None:
        if len(self.fields) >= self.max_fields:
            self.truncated = True
            return
        if isinstance(node, dict):
            self._walk_dict(node, pointer, depth)
            return
        if isinstance(node, list):
            self._walk_list(node, pointer, depth)
            return
        classified = _classify_scalar(node)
        if classified is not None:
            vtype, sample = classified
            self.fields.append(DiscoveredField(pointer, vtype, sample))

    def _walk_dict(self, node: dict[object, object], pointer: str, depth: int) -> None:
        if depth >= self.max_depth:
            self.truncated = True
            return
        for key, child in node.items():
            if len(self.fields) >= self.max_fields:
                self.truncated = True
                return
            if not isinstance(key, str) or "\x00" in key:
                continue
            self.walk(child, f"{pointer}/{escape_pointer_segment(key)}", depth + 1)

    def _walk_list(self, node: list[object], pointer: str, depth: int) -> None:
        if depth >= self.max_depth:
            self.truncated = True
            return
        limit = min(len(node), self.max_array_items)
        if len(node) > self.max_array_items:
            self.truncated = True
        for idx in range(limit):
            if len(self.fields) >= self.max_fields:
                self.truncated = True
                return
            self.walk(node[idx], f"{pointer}/{idx}", depth + 1)


def _scalar_result(value: object) -> tuple[list[DiscoveredField], bool]:
    classified = _classify_scalar(value)
    if classified is None:
        return [], False
    vtype, sample = classified
    return [DiscoveredField(None, vtype, sample)], False


def discover_payload_fields(
    payload: bytes,
    *,
    max_depth: int = 8,
    max_fields: int = 100,
    max_array_items: int = 16,
) -> tuple[list[DiscoveredField], bool]:
    """Extract bounded candidate scalar fields and RFC 6901 pointers from a payload."""
    if not payload or len(payload) > MAX_PAYLOAD_BYTES:
        return [], len(payload) > MAX_PAYLOAD_BYTES
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return [], False
    stripped = text.strip()
    if not stripped:
        return [], False
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return _scalar_result(text)
    if not isinstance(parsed, (dict, list)):
        return _scalar_result(parsed)
    walker = _JsonFieldWalker(
        max_depth=max_depth,
        max_fields=max_fields,
        max_array_items=max_array_items,
    )
    walker.walk(parsed, "", 0)
    return walker.fields, walker.truncated
