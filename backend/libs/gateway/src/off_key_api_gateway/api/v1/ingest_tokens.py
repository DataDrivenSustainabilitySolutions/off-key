"""Push source token management and bounded source auto-discovery (`manage_sources`)."""

from fastapi import APIRouter, Depends, Path, Response
from off_key_core.auth.permissions import Permission
from off_key_core.db.models import User
from off_key_domain.services.catalogue.discovery import (
    SourceDiscoveryRequest,
    SourceDiscoveryResult,
    SourceDiscoveryService,
)
from off_key_domain.services.collection.ingest_tokens import (
    IngestTokenCreate,
    IngestTokenCreated,
    IngestTokenService,
    IngestTokenSummary,
)

from ...providers import get_ingest_token_service, get_source_discovery_service
from ..access import require_permission
from ..errors import DomainErrorRoute

router = APIRouter(route_class=DomainErrorRoute)
manage_sources = require_permission(Permission.manage_sources)
CONNECTION_ID = Path(min_length=1, max_length=160)
TOKEN_ID = Path(min_length=1, max_length=64)


@router.post("/discover", response_model=SourceDiscoveryResult)
async def discover_source(
    payload: SourceDiscoveryRequest,
    user: User = Depends(manage_sources),
    discovery: SourceDiscoveryService = Depends(get_source_discovery_service),
):
    """Run bounded live discovery on an MQTT or HTTP source to infer readings."""
    return await discovery.discover(payload)


@router.get("/{connection_id}/tokens", response_model=list[IngestTokenSummary])
async def list_source_ingest_tokens(
    connection_id: str = CONNECTION_ID,
    user: User = Depends(manage_sources),
    tokens: IngestTokenService = Depends(get_ingest_token_service),
):
    """List scoped ingest tokens for a push source (metadata and hint only)."""
    return await tokens.list_tokens(connection_id)


@router.post(
    "/{connection_id}/tokens", response_model=IngestTokenCreated, status_code=201
)
async def create_source_ingest_token(
    payload: IngestTokenCreate,
    connection_id: str = CONNECTION_ID,
    user: User = Depends(manage_sources),
    tokens: IngestTokenService = Depends(get_ingest_token_service),
):
    """Create a scoped ingest token for a push source. The secret is returned once."""
    return await tokens.create_token(connection_id, payload, created_by=user.id)


@router.delete("/{connection_id}/tokens/{token_id}", status_code=204)
async def revoke_source_ingest_token(
    connection_id: str = CONNECTION_ID,
    token_id: str = TOKEN_ID,
    user: User = Depends(manage_sources),
    tokens: IngestTokenService = Depends(get_ingest_token_service),
):
    """Revoke a push source ingest token immediately."""
    await tokens.revoke_token(connection_id, token_id)
    return Response(status_code=204)
