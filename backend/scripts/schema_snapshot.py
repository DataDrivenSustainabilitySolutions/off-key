"""Record the ORM schema that existing databases must reach through migrations.

A fresh database is built from the ORM models, but an existing one only runs
db/migrations. New tables and indexes reach it through the bootstrap; a change
to a table that already exists does not. The snapshot names the latest
migration, so it can only be refreshed for a changed table once a migration
for that change exists.

    uv run --project backend python backend/scripts/schema_snapshot.py
"""

import json
import sys
from pathlib import Path

from off_key_core.db.migrate import Base, migration_files
from sqlalchemy.dialects import postgresql

SNAPSHOT = Path(__file__).resolve().parents[1] / "tests/database/schema.snapshot.json"


def tables() -> dict[str, list[str]]:
    dialect = postgresql.dialect()
    rendered = {}
    for table in Base.metadata.sorted_tables:
        lines = []
        for column in table.columns:
            default = column.server_default
            line = f"{column.name} {column.type.compile(dialect=dialect)}"
            line += "" if column.nullable else " NOT NULL"
            if default is not None and hasattr(default, "arg"):
                line += f" DEFAULT {getattr(default.arg, 'text', default.arg)}"
            lines.append(line)
        for constraint in table.constraints:
            columns = ", ".join(column.name for column in constraint.columns)
            kind = type(constraint).__name__
            if kind in {"UniqueConstraint", "PrimaryKeyConstraint"}:
                lines.append(f"{kind}({columns})")
            elif kind == "CheckConstraint":
                lines.append(f"CheckConstraint({constraint.name})")
        rendered[table.name] = sorted(lines)
    return dict(sorted(rendered.items()))


def snapshot() -> dict:
    return {"migration": list(migration_files())[-1], "tables": tables()}


def changed_existing_tables(recorded: dict, current: dict) -> list[str]:
    return sorted(
        name
        for name, lines in recorded["tables"].items()
        if current["tables"].get(name) != lines
    )


def main() -> int:
    current = snapshot()
    recorded = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else None
    if recorded:
        changed = changed_existing_tables(recorded, current)
        if changed and current["migration"] == recorded["migration"]:
            print(
                "These existing tables changed without a migration: "
                + ", ".join(changed)
                + ". Existing databases only run db/migrations, so add the next "
                "numbered .sql file in backend/libs/core/src/off_key_core/db/"
                "migrations (and its checksum in test_migration_ledger.py), then "
                "write the snapshot again.",
                file=sys.stderr,
            )
            return 1
    SNAPSHOT.write_text(json.dumps(current, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
