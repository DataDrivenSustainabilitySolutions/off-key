"""The domain services each request works with, one database session apiece.

Routers under api/v1 are transport-only: they receive services from these
providers and never touch a database session, query or transaction directly
(test_api_architecture enforces this). New services take the AsyncSession
directly; the existing repositories stay but are not extended.
"""

from functools import partial

from fastapi import Depends, HTTPException, Request
from off_key_core.db.base import get_db_async
from off_key_domain.config.system_live import get_system_live_settings
from off_key_domain.repositories import (
    AnomalyRepository,
    FavoriteRepository,
    UserRepository,
)
from off_key_domain.services.accounts.agents import AgentService
from off_key_domain.services.accounts.members import MemberService
from off_key_domain.services.accounts.remembered_sessions import (
    RememberedSessionService,
)
from off_key_domain.services.accounts.users import UserService
from off_key_domain.services.catalogue.broker_check import BrokerCheck
from off_key_domain.services.catalogue.discovery import SourceDiscoveryService
from off_key_domain.services.catalogue.source_credentials import (
    SourceCredentialService,
)
from off_key_domain.services.catalogue.system import SystemService
from off_key_domain.services.catalogue.system_live import (
    SystemLiveService,
)
from off_key_domain.services.collection.ingest_tokens import IngestTokenService
from off_key_domain.services.collection.push_ingest import (
    PushIngestGate,
    PushIngestService,
)
from off_key_domain.services.components.library import ComponentLibrary
from off_key_domain.services.components.monitors import (
    start_component_graph_monitor,
)
from off_key_domain.services.data import (
    AlarmService,
    CatalogueDataService,
    FavoriteService,
)
from off_key_domain.services.data.alarm_actions import AlarmActions
from off_key_domain.services.dojo.datasets import DojoDatasets
from off_key_domain.services.dojo.deletions import DojoDeletions
from off_key_domain.services.dojo.experiments import DojoExperiments
from off_key_domain.services.dojo.investigations import (
    DojoInvestigations,
)
from off_key_domain.services.dojo.labels import DojoLabels
from off_key_domain.services.dojo.metrics import DojoMetrics
from off_key_domain.services.dojo.pending_labels import DojoPendingLabels
from off_key_domain.services.dojo.report import DojoReports
from off_key_domain.services.dojo.runs import DojoRuns
from off_key_domain.services.orchestration.ended_monitors import (
    EndedMonitors,
)
from off_key_domain.services.orchestration.radar import (
    RadarOrchestrationService,
)
from off_key_domain.services.pipelines.activation import (
    PipelineActivations,
)
from off_key_domain.services.pipelines.blocks import PipelineBlocks
from off_key_domain.services.pipelines.conversations import ConversationService
from off_key_domain.services.pipelines.forms import start_form_monitor
from off_key_domain.services.pipelines.library import PipelineLibrary
from off_key_domain.services.pipelines.proposals import (
    PipelineProposals,
)
from sqlalchemy.ext.asyncio import AsyncSession

# One session per request, committed when the route returns and before the
# response is sent. FastAPI ends a dependency with the default scope only after
# the response, which answered a write before it was committed and let a read
# sent right after it see the old state.
RequestSession = Depends(get_db_async, scope="function")
# Streaming responses read from the database after the route function returns,
# so they explicitly use request scope and close once the stream finishes.
StreamingSession = Depends(get_db_async, scope="request")


def get_radar_orchestration_service(
    session: AsyncSession = RequestSession,
) -> RadarOrchestrationService:
    return RadarOrchestrationService(session)


def get_ended_monitors(session: AsyncSession = RequestSession) -> EndedMonitors:
    return EndedMonitors(session)


def get_user_service(
    session: AsyncSession = RequestSession,
) -> UserService:
    """Dependency provider for user/account use cases."""
    return UserService(session, UserRepository(session))


def get_favorite_service(
    session: AsyncSession = RequestSession,
) -> FavoriteService:
    """Dependency provider for favorites use cases."""
    return FavoriteService(session, FavoriteRepository(session))


def get_alarm_service(
    session: AsyncSession = RequestSession,
) -> AlarmService:
    """Dependency provider for alarm use cases."""
    return AlarmService(session, AnomalyRepository(session))


async def get_catalogue_data_service(
    session: AsyncSession = RequestSession,
) -> CatalogueDataService:
    """Devices, measurements and evidence by catalogue id, resolved against the
    saved catalogue of this request."""
    return CatalogueDataService(session, await SystemService(session).read())


def get_alarm_actions(session: AsyncSession = RequestSession) -> AlarmActions:
    return AlarmActions(session)


def get_system_service(session: AsyncSession = RequestSession) -> SystemService:
    """Saved catalogue, collection status and policy changes."""
    return SystemService(session)


def get_source_credential_service(
    session: AsyncSession = RequestSession,
) -> SourceCredentialService:
    """Envelope-encrypted DB source credentials."""
    return SourceCredentialService(session)


def get_ingest_token_service(
    session: AsyncSession = RequestSession,
) -> IngestTokenService:
    """Scoped push ingest tokens."""
    return IngestTokenService(session)


def get_source_discovery_service(
    request: Request,
    session: AsyncSession = RequestSession,
) -> SourceDiscoveryService:
    """Bounded MQTT/HTTP source auto-discovery sharing concurrency slots."""
    settings = get_system_live_settings()
    slots = getattr(request.app.state, "source_discovery_slots", None)
    if slots is None:
        import asyncio

        slots = asyncio.Semaphore(settings.SYSTEM_CONNECTION_CHECK_CONCURRENCY)
        request.app.state.source_discovery_slots = slots
    return SourceDiscoveryService(session, settings=settings, slots=slots)


def get_push_ingest_service(
    request: Request,
    session: AsyncSession = RequestSession,
) -> PushIngestService:
    """Batched HTTP/OTLP push ingestion sharing a process-wide backpressure gate."""
    settings = get_system_live_settings()
    gate = getattr(request.app.state, "push_ingest_gate", None)
    if gate is None:
        gate = PushIngestGate(
            max_inflight=settings.PUSH_INGEST_MAX_INFLIGHT,
            acquire_timeout=settings.PUSH_INGEST_QUEUE_TIMEOUT_SECONDS,
        )
        request.app.state.push_ingest_gate = gate
    return PushIngestService(session, gate=gate, settings=settings)


def get_live_service(request: Request) -> SystemLiveService:
    """The process-wide live observation manager started with the app."""
    service = getattr(request.app.state, "system_live", None)
    if service is None:
        raise HTTPException(503, "Live observation is unavailable.")
    return service


def get_broker_check(request: Request) -> BrokerCheck:
    """The process-wide, bounded broker reachability checker."""
    service = getattr(request.app.state, "broker_check", None)
    if service is None:
        raise HTTPException(503, "Connection checks are unavailable.")
    return service


def get_pipeline_library(
    session: AsyncSession = RequestSession,
) -> PipelineLibrary:
    return PipelineLibrary(session)


def get_pipeline_blocks(session: AsyncSession = RequestSession) -> PipelineBlocks:
    return PipelineBlocks(session)


def get_pipeline_proposals(
    session: AsyncSession = RequestSession,
) -> PipelineProposals:
    return PipelineProposals(session)


def get_dojo_datasets(session: AsyncSession = RequestSession) -> DojoDatasets:
    return DojoDatasets(session)


def get_dojo_datasets_streaming(
    session: AsyncSession = StreamingSession,
) -> DojoDatasets:
    return DojoDatasets(session)


def get_dojo_runs(session: AsyncSession = RequestSession) -> DojoRuns:
    return DojoRuns(session)


def get_dojo_experiments(session: AsyncSession = RequestSession) -> DojoExperiments:
    return DojoExperiments(session)


def get_dojo_investigations(
    session: AsyncSession = RequestSession,
) -> DojoInvestigations:
    return DojoInvestigations(session)


def get_dojo_deletions(session: AsyncSession = RequestSession) -> DojoDeletions:
    return DojoDeletions(session)


def get_dojo_labels(session: AsyncSession = RequestSession) -> DojoLabels:
    return DojoLabels(session)


def get_dojo_pending_labels(
    session: AsyncSession = RequestSession,
) -> DojoPendingLabels:
    return DojoPendingLabels(session)


def get_dojo_metrics(session: AsyncSession = RequestSession) -> DojoMetrics:
    return DojoMetrics(session)


def get_dojo_reports(session: AsyncSession = RequestSession) -> DojoReports:
    return DojoReports(session)


def get_pipeline_activations(
    session: AsyncSession = RequestSession,
) -> PipelineActivations:
    return PipelineActivations(session)


def get_form_monitor_starter(session: AsyncSession = RequestSession):
    """Start a setup-form monitor as its equivalent pipeline activation."""
    return partial(start_form_monitor, session)


def get_component_graph_monitor_starter(session: AsyncSession = RequestSession):
    """Start a live or shadow monitor running a pinned component graph."""
    return partial(start_component_graph_monitor, session)


def get_member_service(session: AsyncSession = RequestSession) -> MemberService:
    return MemberService(session)


def get_agent_service(session: AsyncSession = RequestSession) -> AgentService:
    return AgentService(session)


def get_remembered_session_service(
    session: AsyncSession = RequestSession,
) -> RememberedSessionService:
    return RememberedSessionService(session)


def get_conversation_service(
    session: AsyncSession = RequestSession,
) -> ConversationService:
    """Chats between members and agents."""
    return ConversationService(session)


def get_component_library(
    session: AsyncSession = RequestSession,
) -> ComponentLibrary:
    """The component library, its build sandbox and its automated reviewer."""
    from .api.component_reviewer import get_component_reviewer

    return ComponentLibrary(session, reviewer=get_component_reviewer())
