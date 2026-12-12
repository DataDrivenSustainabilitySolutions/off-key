"""Envelope-encrypted source credentials stored in PostgreSQL.

Needs `manage_sources`. Responses return only non-secret metadata; plaintext
secrets are never sent back over the API.
"""

from fastapi import APIRouter, Depends, Path, Response
from off_key_core.auth.permissions import Permission
from off_key_core.db.models import User
from off_key_domain.services.catalogue.source_credentials import (
    CREDENTIAL_ID_PATTERN,
    KekRotationResult,
    SourceCredentialMetadata,
    SourceCredentialService,
    SourceCredentialWrite,
)

from ...providers import get_source_credential_service
from ..access import require_permission
from ..errors import DomainErrorRoute

router = APIRouter(route_class=DomainErrorRoute)
manage_sources = require_permission(Permission.manage_sources)
CREDENTIAL_ID = Path(pattern=CREDENTIAL_ID_PATTERN)


@router.get("", response_model=list[SourceCredentialMetadata])
async def list_source_credentials(
    user: User = Depends(manage_sources),
    credentials: SourceCredentialService = Depends(get_source_credential_service),
):
    """List envelope-encrypted source credentials (metadata only, never secrets)."""
    return await credentials.list_credentials()


@router.put("/{credential_id}", response_model=SourceCredentialMetadata)
async def upsert_source_credential(
    payload: SourceCredentialWrite,
    credential_id: str = CREDENTIAL_ID,
    user: User = Depends(manage_sources),
    credentials: SourceCredentialService = Depends(get_source_credential_service),
):
    """Create or replace an envelope-encrypted MQTT or HTTP source credential."""
    return await credentials.upsert_credential(
        credential_id, payload, created_by=user.id
    )


@router.delete("/{credential_id}", status_code=204)
async def delete_source_credential(
    credential_id: str = CREDENTIAL_ID,
    user: User = Depends(manage_sources),
    credentials: SourceCredentialService = Depends(get_source_credential_service),
):
    """Delete a stored source credential if no saved source still references it."""
    await credentials.delete_credential(credential_id)
    return Response(status_code=204)


@router.post("/rotate-kek", response_model=KekRotationResult)
async def rotate_source_credential_kek(
    user: User = Depends(manage_sources),
    credentials: SourceCredentialService = Depends(get_source_credential_service),
):
    """Re-wrap stored credential DEKs from CREDENTIAL_ENCRYPTION_KEY_PREVIOUS to the primary KEK."""
    return await credentials.rotate_kek()
