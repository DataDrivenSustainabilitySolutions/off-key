"""Component artifacts shared with the browser and release images."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RELEASE_LIBRARY = ROOT / "components/release"


def composer_digest(component: str) -> str:
    """The exact component version selected by a fresh browser."""
    library = ROOT / "frontend/src/features/composer/fixtures/library.json"
    return next(
        entry["digest"]
        for entry in json.loads(library.read_text())
        if entry["component"] == component
    )
