"""Envelope-encrypted source credentials stored in PostgreSQL."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Literal, Self, cast

from off_key_core.db.ingest import SourceCredential
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.system import SystemConfiguration
from off_key_core.schemas.system import SystemDocument
from off_key_core.security.envelope import (
    CredentialKeyUnavailableError,
    EnvelopeError,
    KeyRing,
    SealedEnvelope,
)
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...config.system_live import (
    HttpCredential,
    LiveCredential,
    SystemLiveSettings,
    get_system_live_settings,
)
from ...errors import ConflictError, NotFoundError, ValidationError
from .broker_access import DbCredentials

CREDENTIAL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
CREDENTIAL_REFRESH_CHANNEL = "off_key_credentials_changed"


async def _notify_credential_change(
    session: AsyncSession, protocol: str, credential_id: str
) -> None:
    """Wake running collectors on PostgreSQL after a credential write or delete."""
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        await session.execute(
            select(
                func.pg_notify(
                    CREDENTIAL_REFRESH_CHANNEL, f"{protocol}:{credential_id}"
                )
            )
        )


def _secret_hint(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 4:
        return "••••"
    return f"••••{secret[-4:]}"


class SourceCredentialWrite(BaseModel):
    """Input payload for storing or replacing an encrypted source credential."""

    model_config = ConfigDict(extra="forbid")

    protocol: Literal["mqtt", "http"]
    kind: Literal["userpass", "basic", "bearer", "header"]
    username: str = Field(default="", max_length=512)
    password: SecretStr = SecretStr("")
    token: SecretStr = SecretStr("")
    header: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")

    def _validate_http(self) -> None:
        has_userpass = bool(self.username or self.password.get_secret_value())
        if self.kind == "basic":
            if self.token.get_secret_value() or self.header is not None:
                raise ValueError(
                    "HTTP basic credentials accept only username and password"
                )
            HttpCredential(username=self.username, password=self.password)
        elif self.kind == "bearer":
            if has_userpass or self.header is not None:
                raise ValueError("HTTP bearer credentials accept only token")
            HttpCredential(token=self.token)
        elif self.kind == "header":
            if has_userpass or not self.header:
                raise ValueError("HTTP header credentials require header and token")
            HttpCredential(token=self.token, header=self.header)
        else:
            raise ValueError(
                "HTTP credentials must use kind 'basic', 'bearer', or 'header'"
            )

    @model_validator(mode="after")
    def validate_combination(self) -> Self:
        if self.protocol == "http":
            self._validate_http()
            return self
        if self.kind != "userpass":
            raise ValueError("MQTT credentials must use kind 'userpass'")
        if self.token.get_secret_value() or self.header is not None:
            raise ValueError("MQTT credentials accept only username and password")
        if not self.username and not self.password.get_secret_value():
            raise ValueError("Provide a username or password for MQTT credentials")
        LiveCredential(username=self.username, password=self.password)
        return self

    def secret_payload(self) -> dict[str, str]:
        if self.protocol == "mqtt" or self.kind == "basic":
            return {
                "username": self.username,
                "password": self.password.get_secret_value(),
            }
        payload = {"token": self.token.get_secret_value()}
        if self.header is not None:
            payload["header"] = self.header
        return payload

    def public_metadata(self) -> dict[str, str]:
        if self.protocol == "mqtt" or self.kind == "basic":
            return {
                "username": self.username,
                "secret_hint": _secret_hint(self.password.get_secret_value()),
            }
        meta = {"secret_hint": _secret_hint(self.token.get_secret_value())}
        if self.header is not None:
            meta["header"] = self.header
        return meta


class SourceCredentialMetadata(BaseModel):
    """Public metadata for a stored credential; never contains plaintext secrets."""

    id: str
    protocol: Literal["mqtt", "http"]
    kind: Literal["userpass", "basic", "bearer", "header"]
    username: str | None = None
    header: str | None = None
    secret_hint: str = ""
    kek_id: str
    needs_rotation: bool = False
    created_at: datetime
    updated_at: datetime


class KekRotationResult(BaseModel):
    """Summary returned after re-wrapping credential DEKs under the primary KEK."""

    primary_kek_id: str
    rotated: int
    already_current: int


def _envelope_from_row(row: SourceCredential) -> SealedEnvelope:
    return SealedEnvelope(
        kek_id=row.kek_id,
        wrapped_dek=bytes(row.wrapped_dek),
        dek_nonce=bytes(row.dek_nonce),
        ciphertext=bytes(row.ciphertext),
        data_nonce=bytes(row.data_nonce),
    )


def _to_metadata(
    row: SourceCredential, primary_kek_id: str | None
) -> SourceCredentialMetadata:
    meta = row.meta or {}
    return SourceCredentialMetadata(
        id=row.id,
        protocol=cast(Literal["mqtt", "http"], row.protocol),
        kind=cast(Literal["userpass", "basic", "bearer", "header"], row.kind),
        username=meta.get("username"),
        header=meta.get("header"),
        secret_hint=meta.get("secret_hint", ""),
        kek_id=row.kek_id,
        needs_rotation=bool(primary_kek_id and row.kek_id != primary_kek_id),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _decrypt_row(
    row: SourceCredential, keyring: KeyRing
) -> LiveCredential | HttpCredential:
    payload = keyring.open(row.id, row.protocol, _envelope_from_row(row))
    if row.protocol == "mqtt":
        return LiveCredential(
            username=str(payload.get("username", "")),
            password=SecretStr(str(payload.get("password", ""))),
        )
    if row.kind == "basic":
        return HttpCredential(
            username=str(payload.get("username", "")),
            password=SecretStr(str(payload.get("password", ""))),
        )
    return HttpCredential(
        token=SecretStr(str(payload.get("token", ""))),
        header=payload.get("header"),
    )


async def load_db_credentials(
    session: AsyncSession,
    *,
    refs: Collection[tuple[str, str]] | None = None,
    settings: SystemLiveSettings | None = None,
) -> DbCredentials:
    """Decrypt referenced (or all) DB source credentials in memory for immediate use."""
    if refs is not None and not refs:
        return {}
    live_settings = settings or get_system_live_settings()
    keyring = live_settings.keyring()
    if not keyring.configured and not keyring._keys:
        return {}
    stmt = select(SourceCredential)
    if refs is not None:
        ids = {cred_id for _, cred_id in refs}
        stmt = stmt.where(SourceCredential.id.in_(ids))
    rows = (await session.scalars(stmt)).all()
    resolved: DbCredentials = {}
    for row in rows:
        key = (row.protocol, row.id)
        if refs is not None and key not in refs:
            continue
        try:
            resolved[key] = _decrypt_row(row, keyring)
        except EnvelopeError:
            # Fail closed: unopenable credentials act as missing until operator
            # restores the matching KEK.
            continue
    return resolved


class SourceCredentialService:
    """Manage envelope-encrypted source credentials in PostgreSQL."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: SystemLiveSettings | None = None,
    ) -> None:
        self.session = session
        self.settings = settings or get_system_live_settings()

    def _keyring(self) -> KeyRing:
        try:
            return self.settings.keyring()
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    async def list_credentials(self) -> list[SourceCredentialMetadata]:
        keyring = self._keyring()
        rows = (
            await self.session.scalars(
                select(SourceCredential).order_by(SourceCredential.id.asc())
            )
        ).all()
        return [_to_metadata(row, keyring.primary_id) for row in rows]

    async def upsert_credential(
        self,
        credential_id: str,
        payload: SourceCredentialWrite,
        *,
        created_by: int | None,
    ) -> SourceCredentialMetadata:
        await require_application_writes(self.session)
        keyring = self._keyring()
        try:
            sealed = keyring.seal(
                credential_id, payload.protocol, payload.secret_payload()
            )
        except CredentialKeyUnavailableError as exc:
            raise ValidationError(str(exc)) from exc

        now = datetime.now(UTC)
        row = await self.session.get(SourceCredential, credential_id)
        if row is None:
            row = SourceCredential(
                id=credential_id,
                protocol=payload.protocol,
                kind=payload.kind,
                meta=payload.public_metadata(),
                kek_id=sealed.kek_id,
                wrapped_dek=sealed.wrapped_dek,
                dek_nonce=sealed.dek_nonce,
                ciphertext=sealed.ciphertext,
                data_nonce=sealed.data_nonce,
                created_by=created_by,
                created_at=now,
                updated_at=now,
            )
            self.session.add(row)
        else:
            if row.protocol != payload.protocol:
                raise ConflictError(
                    f"Credential '{credential_id}' belongs to protocol "
                    f"'{row.protocol}'. Delete it first before reusing the name "
                    "for another protocol."
                )
            row.kind = payload.kind
            row.meta = payload.public_metadata()
            row.kek_id = sealed.kek_id
            row.wrapped_dek = sealed.wrapped_dek
            row.dek_nonce = sealed.dek_nonce
            row.ciphertext = sealed.ciphertext
            row.data_nonce = sealed.data_nonce
            row.updated_at = now
        await self.session.flush()
        await _notify_credential_change(self.session, payload.protocol, credential_id)
        return _to_metadata(row, keyring.primary_id)

    async def delete_credential(self, credential_id: str) -> None:
        await require_application_writes(self.session)
        row = await self.session.get(SourceCredential, credential_id)
        if row is None:
            raise NotFoundError(f"Source credential '{credential_id}' not found.")
        config_row = await self.session.get(SystemConfiguration, 1)
        if config_row is not None:
            document = SystemDocument.model_validate(config_row.document)
            referencing = [
                conn.label
                for conn in document.connections
                if conn.credential_ref == credential_id
                and conn.protocol == row.protocol
            ]
            if referencing:
                names = ", ".join(referencing)
                raise ConflictError(
                    f"Credential '{credential_id}' is still referenced by saved "
                    f"source(s): {names}. Remove the reference before deleting it."
                )
        protocol = row.protocol
        await self.session.delete(row)
        await self.session.flush()
        await _notify_credential_change(self.session, protocol, credential_id)

    async def rotate_kek(self) -> KekRotationResult:
        """Re-wrap DEKs currently encrypted under a previous KEK onto the primary."""
        await require_application_writes(self.session)
        keyring = self._keyring()
        if not keyring.configured or keyring.primary_id is None:
            raise ValidationError(
                "Credential encryption key is not configured by the operator."
            )
        rows = (await self.session.scalars(select(SourceCredential))).all()
        rotated = 0
        already_current = 0
        now = datetime.now(UTC)
        for row in rows:
            if row.kek_id == keyring.primary_id:
                already_current += 1
                continue
            try:
                rewrapped = keyring.rewrap(
                    row.id, row.protocol, _envelope_from_row(row)
                )
            except EnvelopeError as exc:
                raise ValidationError(
                    f"Cannot rotate credential '{row.id}': {exc}"
                ) from exc
            row.kek_id = rewrapped.kek_id
            row.wrapped_dek = rewrapped.wrapped_dek
            row.dek_nonce = rewrapped.dek_nonce
            row.updated_at = now
            rotated += 1
        await self.session.flush()
        return KekRotationResult(
            primary_kek_id=keyring.primary_id,
            rotated=rotated,
            already_current=already_current,
        )
