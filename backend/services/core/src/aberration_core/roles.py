"""Composable runtime roles for ``aberration-core``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from enum import StrEnum

from fastapi import FastAPI, HTTPException, Request, Response, status
from off_key_api_gateway.app import build_app as build_gateway_app
from off_key_api_gateway.app import lifespan as gateway_lifespan
from off_key_api_gateway.settings import AppSettings, DemoSettings, get_app_settings
from off_key_core.config.logs import logger
from off_key_core.db.base import get_async_session_local, get_engine
from off_key_core.db.migrate import (
    MigrationLockBusyError,
    apply_migrations,
    verify_migrations,
)
from off_key_domain.config.config import (
    RadarWorkloadLifecycle,
    TacticConfig,
    get_tactic_settings,
)
from off_key_domain.config.system_live import get_system_live_settings
from off_key_domain.services.catalogue.broker_access import BrokerRouteAccess
from off_key_domain.services.collection.collector import SystemCollector
from off_key_domain.services.data.alarm_notifier import AlarmNotifier
from off_key_domain.services.orchestration.radar import RadarOrchestrationService
from off_key_domain.services.orchestration.radar_workloads import RadarWorkloadManager
from off_key_domain.services.orchestration.reconciliation import (
    RadarStatusReconciliationService,
)
from off_key_domain.services.pipelines.supervisor import PipelineActivationSupervisor
from sqlalchemy import text

from .metrics import DatabaseProbe, readiness_problems


class Role(StrEnum):
    ALL = "all"
    API = "api"
    CONTROL = "control"
    INGEST = "ingest"
    MIGRATE = "migrate"


SERVER_ROLES: frozenset[Role] = frozenset({Role.API, Role.CONTROL, Role.INGEST})


def parse_roles(raw: str) -> frozenset[Role]:
    """Parse ``--role`` values such as ``all``, ``api``, or ``control,ingest``."""
    tokens = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not tokens:
        raise ValueError("At least one role is required")
    parsed: set[Role] = set()
    for token in tokens:
        try:
            role = Role(token)
        except ValueError as exc:
            allowed = ", ".join(item.value for item in Role)
            raise ValueError(
                f"Unknown role {token!r}; expected one of: {allowed}"
            ) from exc
        parsed.add(role)
    if Role.MIGRATE in parsed and len(parsed) > 1:
        raise ValueError("The 'migrate' role cannot be combined with server roles")
    if Role.ALL in parsed:
        return SERVER_ROLES
    return frozenset(parsed)


class SchemaStartup(StrEnum):
    """What a server does to the database schema before it serves."""

    # Migrate in place: the appliance and local stacks, which have no release job.
    APPLY = "apply"
    # Refuse to start on a pending migration: production, where the release job
    # migrates behind its maintenance fence and backup.
    VERIFY = "verify"


def _ping_database() -> None:
    with get_engine().begin() as conn:
        conn.execute(text("SELECT 1"))


def _apply_migrations_sync() -> dict:
    with get_engine().begin() as conn:
        return apply_migrations(conn)


def _verify_migrations_sync() -> dict:
    with get_engine().begin() as conn:
        return verify_migrations(conn)


async def _wait_for_database(
    *, max_retries: int, delay: float, sleep: Callable[[float], Awaitable[None]]
) -> None:
    for attempt in range(1, max_retries + 1):
        try:
            await asyncio.to_thread(_ping_database)
            return
        except Exception as exc:
            logger.warning(
                "Database connection attempt %d/%d failed: %s",
                attempt,
                max_retries,
                exc,
            )
            if attempt >= max_retries:
                raise RuntimeError(
                    f"Database not available after {max_retries} attempts"
                ) from exc
            await sleep(delay)


async def wait_and_apply_migrations(
    *,
    max_retries: int = 30,
    delay: float = 2.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict:
    """Wait for PostgreSQL availability and apply ledger-tracked SQL migrations."""
    await _wait_for_database(max_retries=max_retries, delay=delay, sleep=sleep)
    logger.info("Applying database migrations")
    for attempt in range(1, max_retries + 1):
        try:
            result = await asyncio.to_thread(_apply_migrations_sync)
        except MigrationLockBusyError:
            logger.warning(
                "Database migration lock busy (attempt %d/%d); retrying",
                attempt,
                max_retries,
            )
            if attempt >= max_retries:
                raise
            await sleep(delay)
            continue
        logger.info(
            "Database migrations complete (fresh=%s applied=%d)",
            result.get("fresh", False),
            len(result.get("applied", ())),
        )
        return result
    raise RuntimeError("Database migration retries exhausted")


async def wait_and_verify_migrations(
    *,
    max_retries: int = 30,
    delay: float = 2.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict:
    """Wait for PostgreSQL and require every migration applied, changing nothing."""
    await _wait_for_database(max_retries=max_retries, delay=delay, sleep=sleep)
    result = await asyncio.to_thread(_verify_migrations_sync)
    logger.info("Database schema verified (applied=%d)", len(result["applied"]))
    return result


async def prepare_schema(mode: SchemaStartup) -> dict:
    """Bring the schema to this release's, or confirm it already is."""
    if mode is SchemaStartup.VERIFY:
        return await wait_and_verify_migrations()
    return await wait_and_apply_migrations()


async def _teardown_ephemeral_radar_workloads(phase: str) -> None:
    """Destroy all managed RADAR workloads and clear DB service records."""
    session_factory = get_async_session_local()
    async with session_factory() as session:
        service = RadarOrchestrationService(session)
        summary = await service.teardown_managed_radar_workloads()

    logger.info(
        "Ephemeral RADAR cleanup complete (%s): targeted=%d removed=%d db_rows=%d",
        phase,
        summary["workloads_targeted"],
        summary["workloads_removed"],
        summary["db_rows_deleted"],
    )


@asynccontextmanager
async def _control_lifespan(
    app: FastAPI, config: TacticConfig
) -> AsyncGenerator[None, None]:
    """Run RADAR reconciliation, the activation supervisor and alarm email."""
    app.state.reconciliation_service = None
    app.state.pipeline_activation_supervisor = None
    app.state.alarm_notifier = None
    started_control = False
    try:
        if config.radar_workload_lifecycle == RadarWorkloadLifecycle.EPHEMERAL:
            await _teardown_ephemeral_radar_workloads(phase="startup")
        else:
            logger.info(
                "RADAR workload lifecycle is persistent; startup cleanup skipped"
            )

        if config.reconciliation_enabled:
            reconciliation_service = RadarStatusReconciliationService(
                interval_seconds=config.reconciliation_interval,
                terminal_service_retention_hours=config.terminal_service_retention_hours,
            )
            app.state.reconciliation_service = reconciliation_service
            await reconciliation_service.start()
            logger.info(
                "Status reconciliation enabled (interval=%ss)",
                config.reconciliation_interval,
            )
        else:
            logger.info("Status reconciliation disabled")

        supervisor = PipelineActivationSupervisor(RadarWorkloadManager())
        app.state.pipeline_activation_supervisor = supervisor
        await supervisor.start()

        # The public demo and installations with email disabled drop queued
        # notifications without attempting SMTP delivery.
        from pydantic_settings import BaseSettings, SettingsConfigDict

        class _EmailToggle(BaseSettings):
            model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")
            EMAIL_NOTIFICATIONS_ENABLED: bool = True

        notifier = AlarmNotifier(
            enabled=(
                not DemoSettings().DEMO_MODE
                and _EmailToggle().EMAIL_NOTIFICATIONS_ENABLED
            )
        )
        app.state.alarm_notifier = notifier
        await notifier.start()
        started_control = True
        yield
    finally:
        for attribute in (
            "alarm_notifier",
            "pipeline_activation_supervisor",
            "reconciliation_service",
        ):
            service = getattr(app.state, attribute, None)
            if service is not None:
                try:
                    await service.stop()
                except Exception:
                    logger.exception("Error stopping %s", attribute)
                setattr(app.state, attribute, None)
        if (
            config.radar_workload_lifecycle == RadarWorkloadLifecycle.EPHEMERAL
            and started_control
        ):
            try:
                await _teardown_ephemeral_radar_workloads(phase="shutdown")
            except Exception:
                logger.exception("Failed to teardown ephemeral RADAR workloads")


@asynccontextmanager
async def _ingest_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Run the direct-to-TimescaleDB SystemCollector."""
    app.state.system_collector = None
    collector = SystemCollector(
        access_resolver=BrokerRouteAccess(get_system_live_settings()),
    )
    app.state.system_collector = collector
    try:
        await collector.start()
        yield
    finally:
        try:
            await collector.stop()
        except Exception:
            logger.exception("Error stopping system_collector")
        app.state.system_collector = None


@asynccontextmanager
async def _probe_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Ask the database for its health in the background, for metrics and readiness."""
    probe = DatabaseProbe(get_async_session_local())
    app.state.database_probe = probe
    probe.start()
    try:
        yield
    finally:
        await probe.stop()
        app.state.database_probe = None


def _compose_lifespan(roles: frozenset[Role], *, schema: SchemaStartup | None):
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        app.state.ready = False
        app.state.schema_ready = False
        app.state.active_roles = sorted(role.value for role in roles)
        async with AsyncExitStack() as stack:
            try:
                if schema is not None:
                    await prepare_schema(schema)
                app.state.schema_ready = True
                await stack.enter_async_context(_probe_lifespan(app))
                if Role.CONTROL in roles:
                    config = get_tactic_settings().config
                    await stack.enter_async_context(_control_lifespan(app, config))
                if Role.INGEST in roles:
                    await stack.enter_async_context(_ingest_lifespan(app))
                if Role.API in roles:
                    await stack.enter_async_context(gateway_lifespan(app))
                app.state.ready = True
                yield
            finally:
                app.state.ready = False

    return lifespan


def _attach_readiness_probes(app: FastAPI, roles: frozenset[Role]) -> None:
    role_names = sorted(role.value for role in roles)

    @app.get("/ready", include_in_schema=False)
    async def readiness_check(request: Request, response: Response) -> dict:
        problems = readiness_problems(request.app)
        if problems:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {
                "status": "not_ready",
                "service": "aberration-core",
                "roles": role_names,
                "problems": problems,
            }
        return {"status": "ready", "service": "aberration-core", "roles": role_names}

    @app.get("/ready/schema", include_in_schema=False)
    async def schema_ready_check(request: Request) -> dict:
        if getattr(request.app.state, "schema_ready", False):
            return {"status": "ready", "schema_ready": True}
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Schema initialization still in progress",
        )


def build_role_app(
    roles: frozenset[Role],
    *,
    schema: SchemaStartup | None = SchemaStartup.APPLY,
    app_settings: AppSettings | None = None,
    demo_settings: DemoSettings | None = None,
) -> FastAPI:
    """Build the FastAPI application for the requested set of server roles.

    ``schema`` None leaves the schema alone, for an app whose database a test
    has prepared.
    """
    if Role.MIGRATE in roles or not roles:
        raise ValueError("build_role_app requires one or more server roles")

    composed = _compose_lifespan(roles, schema=schema)

    if Role.API in roles:
        app = build_gateway_app(
            app_settings or get_app_settings(),
            demo_settings=demo_settings,
            app_lifespan=composed,
            service_name="aberration-core",
        )
    else:
        app = FastAPI(
            title="aberration-core",
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
            lifespan=composed,
        )

        @app.get("/health", include_in_schema=False)
        async def worker_health() -> dict:
            return {
                "status": "healthy",
                "service": "aberration-core",
                "roles": sorted(role.value for role in roles),
            }

    app.state.ready = False
    app.state.schema_ready = False
    app.state.active_roles = sorted(role.value for role in roles)
    _attach_readiness_probes(app, roles)
    return app
