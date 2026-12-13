"""Management of source-scoped push ingest tokens."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from off_key_core.auth.ingest_tokens import (
    ingest_token_digest,
    ingest_token_hint,
    new_ingest_token,
)
from off_key_core.db.ingest import IngestToken
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.system import SystemConfiguration
from off_key_core.schemas.system import SystemDocument
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import NotFoundError, ValidationError


class IngestTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    expires_at: datetime | None = None


class IngestTokenSummary(BaseModel):
    id: str
    connection_id: str
    name: str
    token_hint: str
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None


class IngestTokenCreated(IngestTokenSummary):
    """Returned once on token creation; plaintext token is never retrievable again."""

    token: str


def _summary(row: IngestToken) -> IngestTokenSummary:
    return IngestTokenSummary(
        id=row.id,
        connection_id=row.connection_id,
        name=row.name,
        token_hint=row.token_hint,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        expires_at=row.expires_at,
    )


class IngestTokenService:
    """Create, list, and revoke push ingest tokens scoped to one push source."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _require_push_connection(self, connection_id: str) -> None:
        config_row = await self.session.get(SystemConfiguration, 1)
        if config_row is None:
            raise NotFoundError(f"Push source '{connection_id}' not found.")
        document = SystemDocument.model_validate(config_row.document)
        connection = next(
            (conn for conn in document.connections if conn.id == connection_id), None
        )
        if connection is None:
            raise NotFoundError(f"Push source '{connection_id}' not found.")
        if connection.protocol != "push":
            raise ValidationError(
                f"Source '{connection_id}' uses protocol "
                f"'{connection.protocol}', not 'push'."
            )

    async def list_tokens(self, connection_id: str) -> list[IngestTokenSummary]:
        await self._require_push_connection(connection_id)
        rows = (
            await self.session.scalars(
                select(IngestToken)
                .where(IngestToken.connection_id == connection_id)
                .order_by(IngestToken.created_at.desc())
            )
        ).all()
        return [_summary(row) for row in rows]

    async def create_token(
        self,
        connection_id: str,
        payload: IngestTokenCreate,
        *,
        created_by: int | None,
    ) -> IngestTokenCreated:
        await require_application_writes(self.session)
        await self._require_push_connection(connection_id)
        name = payload.name.strip()
        if not name:
            raise ValidationError("Token name must not be blank.")
        expires_at = payload.expires_at
        if expires_at is not None:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            else:
                expires_at = expires_at.astimezone(UTC)
            if expires_at <= datetime.now(UTC):
                raise ValidationError("Token expiration must be in the future.")

        plaintext = new_ingest_token()
        now = datetime.now(UTC)
        row = IngestToken(
            id=uuid4().hex,
            connection_id=connection_id,
            name=name,
            token_hash=ingest_token_digest(plaintext),
            token_hint=ingest_token_hint(plaintext),
            created_by=created_by,
            created_at=now,
            expires_at=expires_at,
        )
        self.session.add(row)
        await self.session.flush()
        return IngestTokenCreated(
            **_summary(row).model_dump(),
            token=plaintext,
        )

    async def revoke_token(self, connection_id: str, token_id: str) -> None:
        await require_application_writes(self.session)
        row = await self.session.scalar(
            select(IngestToken).where(
                IngestToken.id == token_id,
                IngestToken.connection_id == connection_id,
            )
        )
        if row is None:
            raise NotFoundError(f"Ingest token '{token_id}' not found.")
        await self.session.delete(row)
        await self.session.flush()
