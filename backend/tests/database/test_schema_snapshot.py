"""An ORM change to an existing table ships with the migration that makes it."""

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/schema_snapshot.py"
spec = importlib.util.spec_from_file_location("schema_snapshot", SCRIPT)
schema_snapshot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(schema_snapshot)


def test_the_snapshot_matches_the_models_and_migrations():
    recorded = json.loads(schema_snapshot.SNAPSHOT.read_text())
    assert recorded == schema_snapshot.snapshot(), (
        "The ORM schema or the migrations changed. Run `uv run --project backend "
        "python backend/scripts/schema_snapshot.py`; it refuses when an existing "
        "table changed without a new migration."
    )


def test_a_changed_table_needs_a_new_migration():
    recorded = {"migration": "001.sql", "tables": {"a": ["x INTEGER"], "b": []}}
    current = {"migration": "001.sql", "tables": {"a": ["x TEXT"], "b": [], "c": []}}
    assert schema_snapshot.changed_existing_tables(recorded, current) == ["a"]
