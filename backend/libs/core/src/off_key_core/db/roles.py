"""Database logins with only the privileges each service needs.

The superuser the database image creates is used by the database container and
by this provisioning step alone. ``aberration_core`` owns the schema and applies
migrations, without superuser rights, so it cannot run server programs or read
server files. ``aberration_radar`` is the RADAR pool, its monitor children and
the Dojo workers: it reads and writes rows, cannot change the schema, and cannot
read member logins, sessions, agent keys or source credentials.

Run as the superuser, before migrations::

    python -m off_key_core.db.roles apply
"""

import argparse
import json

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..config.validation import SECRETS_DIR

CORE_ROLE = "aberration_core"
RADAR_ROLE = "aberration_radar"
# Tables holding credentials or identities; no RADAR code reads them.
RADAR_DENIED_TABLES = (
    "agents",
    "agent_owners",
    "design_conversations",
    "design_messages",
    "hosted_agents",
    "ingest_tokens",
    "remembered_sessions",
    "revoked_access_tokens",
    "source_credentials",
    "users",
)
_LOGIN = "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT"


class DatabaseRoleSettings(BaseSettings):
    """The passwords provisioning sets; each service gets only its own."""

    model_config = SettingsConfigDict(
        secrets_dir=SECRETS_DIR, case_sensitive=True, extra="ignore", frozen=True
    )

    CORE_DATABASE_PASSWORD: SecretStr = Field(min_length=1)
    RADAR_DATABASE_PASSWORD: SecretStr = Field(min_length=1)


def _run(connection: Connection, template: str, *values: str) -> None:
    """Run ``template`` after PostgreSQL's ``format()`` quoted names and values."""
    names = [f"v{index}" for index in range(len(values))]
    arguments = "".join(f", CAST(:{name} AS text)" for name in names)
    statement = connection.scalar(
        text(f"SELECT format(CAST(:template AS text){arguments})"),
        {"template": template, **dict(zip(names, values, strict=True))},
    )
    connection.exec_driver_sql(statement)


def _ensure_login(connection: Connection, role: str, password: str) -> None:
    exists = connection.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
    )
    verb = "ALTER" if exists else "CREATE"
    _run(connection, f"{verb} ROLE %I WITH {_LOGIN} PASSWORD %L", role, password)


def _prepare_schema_ownership(connection: Connection, database: str) -> None:
    """Grant database and public schema ownership to ``aberration_core``."""
    _run(connection, "ALTER DATABASE %I OWNER TO %I", database, CORE_ROLE)
    _run(connection, "ALTER SCHEMA public OWNER TO %I", CORE_ROLE)
    _run(connection, "REVOKE ALL ON DATABASE %I FROM PUBLIC", database)
    _run(connection, "REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    _run(connection, "GRANT CONNECT ON DATABASE %I TO %I", database, RADAR_ROLE)


def provision_roles(
    connection: Connection, *, core_password: str, radar_password: str
) -> dict:
    """Create or update both logins and grant schema ownership to ``aberration_core``.

    Idempotent; the caller is a superuser and owns the transaction.
    """
    database = connection.scalar(text("SELECT current_database()"))
    connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS timescaledb")
    _ensure_login(connection, CORE_ROLE, core_password)
    _ensure_login(connection, RADAR_ROLE, radar_password)
    _prepare_schema_ownership(connection, database)
    grant_service_access(connection)
    return {"database": database, "roles": [CORE_ROLE, RADAR_ROLE]}


def grant_service_access(connection: Connection) -> None:
    """Give ``aberration_radar`` row access to every table but the denied ones.

    Runs after each schema bootstrap, as the schema owner, so tables a migration
    adds are covered too. A database without the role (tests, a superuser-only
    development stack) is left alone.
    """
    if not connection.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": RADAR_ROLE}
    ):
        return
    for statement in (
        "GRANT USAGE ON SCHEMA public TO %I",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I",
        "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO %I",
    ):
        _run(connection, statement, RADAR_ROLE)
    for table in RADAR_DENIED_TABLES:
        if connection.scalar(text("SELECT to_regclass(:name)"), {"name": table}):
            _run(connection, "REVOKE ALL ON TABLE %I FROM %I", table, RADAR_ROLE)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["apply"])
    parser.parse_args()
    from .base import get_engine

    settings = DatabaseRoleSettings()
    with get_engine().begin() as connection:
        result = provision_roles(
            connection,
            core_password=settings.CORE_DATABASE_PASSWORD.get_secret_value(),
            radar_password=settings.RADAR_DATABASE_PASSWORD.get_secret_value(),
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
