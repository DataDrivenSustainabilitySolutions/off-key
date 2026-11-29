---
paths:
  - "backend/libs/core/src/off_key_core/db/migrations/**"
  - "backend/libs/core/src/off_key_core/db/migrate.py"
  - "backend/libs/core/src/off_key_core/db/models.py"
  - "backend/libs/core/src/off_key_core/db/schema.py"
---

# Changing the database schema

A fresh database never runs the SQL migrations: `apply_migrations` builds it
from the ORM models (`bootstrap_schema`) and only records each migration. An
existing database runs the SQL. So a schema change needs both:

1. The change in `models.py` (or `schema.py`), which is what fresh databases and
   every test database get.
2. A new numbered file in `db/migrations/` that brings an existing database to
   the same state. Write it so it also succeeds on a schema that already has
   the change (`IF NOT EXISTS`, `IF EXISTS`).

Never edit, rename or remove a released migration: deployed databases refuse to
start when a checksum differs. Add the new file's checksum to `APPLIED_CHECKSUMS`
in `backend/tests/database/test_migration_ledger.py`; that test runs in
`make check` and prints the checksum it expects.

The tests that apply migrations to a real database are marked `postgres` and run
in CI's collection lane, which pull requests skip. When a change touched the
migrations, `models.py` or `schema.py` broke them before (#641), main broke
after merging. So either:

- add the `full-ci` label to the pull request before CI runs, or
- run them locally against the production TimescaleDB image (needs Docker):

  ```bash
  image="$(python3 .github/scripts/release_image.py postgres)"
  docker run -d --rm --name offkey-schema-test -p 127.0.0.1:25432:5432 \
    -e POSTGRES_USER=schema_test -e POSTGRES_PASSWORD=schema-test -e POSTGRES_DB=schema_test "$image"
  TEST_SCHEMA_DATABASE_URL=postgresql+asyncpg://schema_test:schema-test@127.0.0.1:25432/schema_test \
    uv run --project backend python -m pytest -q -m "postgres and not radar_integration"
  docker stop offkey-schema-test
  ```

A plain PostgreSQL server is not enough: the schema needs TimescaleDB's
`create_hypertable`.
