"""Enforce strict layered package boundaries across backend libraries and core runtime.

Allowed dependency DAG:
  aberration_core -> {off_key_api_gateway, off_key_domain, off_key_core}
  off_key_api_gateway -> {off_key_domain, off_key_core}
  off_key_domain -> {off_key_core}
  off_key_core -> {}
  aberration (the SDK) -> {}, as it calls the API over HTTP
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]

LAYER_FORBIDDEN_IMPORTS: dict[Path, set[str]] = {
    BACKEND / "libs/core/src/off_key_core": {
        "off_key_domain",
        "off_key_api_gateway",
        "aberration_core",
    },
    BACKEND / "libs/domain/src/off_key_domain": {
        "off_key_api_gateway",
        "aberration_core",
    },
    BACKEND / "libs/gateway/src/off_key_api_gateway": {
        "aberration_core",
    },
    BACKEND / "libs/sdk/src/aberration": {
        "off_key_core",
        "off_key_domain",
        "off_key_api_gateway",
        "aberration_core",
    },
}


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".", 1)[0])
    return roots


@pytest.mark.parametrize(
    ("layer_dir", "forbidden"),
    list(LAYER_FORBIDDEN_IMPORTS.items()),
    ids=lambda item: item.name if isinstance(item, Path) else "forbidden",
)
def test_layer_does_not_import_higher_layers(layer_dir: Path, forbidden: set[str]):
    assert layer_dir.is_dir(), f"Expected layer directory {layer_dir}"
    violations: list[str] = []
    for file in sorted(layer_dir.rglob("*.py")):
        found = _imported_roots(file) & forbidden
        if found:
            rel = file.relative_to(BACKEND)
            violations.append(f"{rel} imports {sorted(found)}")
    assert violations == []
