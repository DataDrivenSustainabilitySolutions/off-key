"""CLI entrypoint for ``aberration-core``."""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import uvicorn
from off_key_api_gateway.app import VALIDATION_SPECS as GATEWAY_VALIDATION_SPECS
from off_key_core.config.bootstrap import start_service
from off_key_core.config.database import get_database_settings
from off_key_core.config.logging import get_logging_settings
from off_key_core.config.logs import logger
from off_key_core.config.telemetry import get_telemetry_settings
from off_key_core.db.base import get_async_engine, get_engine
from off_key_core.metrics import serve_metrics
from off_key_domain.config.config import get_tactic_settings
from off_key_domain.config.system_live import get_system_live_settings

from .metrics import CoreCollector
from .roles import (
    Role,
    SchemaStartup,
    build_role_app,
    parse_roles,
    wait_and_apply_migrations,
)

LOGGING_CONFIG = Path(__file__).parent / "logging.yaml"


def _validation_specs(
    roles: frozenset[Role], *, schema: SchemaStartup
) -> list[tuple[str, Callable[[], Any]]]:
    specs: list[tuple[str, Callable[[], Any]]] = [
        ("logging", get_logging_settings),
        ("database", get_database_settings),
    ]
    if schema is SchemaStartup.APPLY or Role.MIGRATE in roles:
        specs.append(("telemetry", get_telemetry_settings))
    if Role.API in roles:
        seen = {name for name, _ in specs}
        for name, loader in GATEWAY_VALIDATION_SPECS:
            if name not in seen:
                specs.append((name, loader))
                seen.add(name)
    else:
        if Role.CONTROL in roles:
            specs.append(("tactic", lambda: get_tactic_settings().config))
        if Role.INGEST in roles:
            specs.append(("system_live", get_system_live_settings))
    return specs


async def _run_migrate() -> None:
    try:
        await wait_and_apply_migrations()
    finally:
        get_engine().dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aberration-core",
        description="Run Aberration core roles (all, api, control, ingest, migrate).",
    )
    parser.add_argument(
        "--role",
        default=os.environ.get("ABERRATION_ROLE", "all"),
        help=(
            "Role(s) to run: all (default), api, control, ingest, migrate, "
            "or comma-separated server roles such as control,ingest."
        ),
    )
    parser.add_argument("--host", default="0.0.0.0", help="HTTP bind address.")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8000")),
        help="HTTP bind port (default: 8000).",
    )
    parser.add_argument(
        "--root-path",
        default="",
        help="ASGI root_path prefix when served behind a stripping proxy (e.g. /api).",
    )
    parser.add_argument(
        "--schema",
        type=SchemaStartup,
        choices=list(SchemaStartup),
        default=SchemaStartup.APPLY,
        help=(
            "apply (default): migrate the database on start. verify: refuse to "
            "start unless a release job already applied every migration."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        roles = parse_roles(args.role)
    except ValueError as exc:
        parser.error(str(exc))

    start_service(
        "aberration-core",
        LOGGING_CONFIG,
        _validation_specs(roles, schema=args.schema),
        context="Aberration core configuration",
    )

    if roles == frozenset({Role.MIGRATE}):
        logger.info("Running aberration-core one-shot migration (--role migrate)")
        asyncio.run(_run_migrate())
        return

    role_list = ",".join(sorted(role.value for role in roles))
    logger.info(
        "Starting aberration-core (roles=%s) on %s:%s",
        role_list,
        args.host,
        args.port,
    )
    app = build_role_app(roles, schema=args.schema)
    serve_metrics(
        "aberration-core", CoreCollector(app, pool=lambda: get_async_engine().pool)
    )
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        root_path=args.root_path,
        log_level=get_logging_settings().LOG_LEVEL.lower(),
        log_config=None,
    )
