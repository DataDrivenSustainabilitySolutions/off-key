"""Database models for encrypted source credentials, scoped ingest tokens, and push idempotency."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class SourceCredential(Base):
    """Envelope-encrypted credentials for MQTT or HTTP catalogue sources."""

    __tablename__ = "source_credentials"
    __table_args__ = (
        CheckConstraint(
            "protocol IN ('mqtt', 'http')",
            name="ck_source_credentials_protocol",
        ),
        CheckConstraint(
            "kind IN ('userpass', 'basic', 'bearer', 'header')",
            name="ck_source_credentials_kind",
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    protocol: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    # Non-secret display hints only (e.g. username, header_name, secret_hint).
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict, server_default="{}"
    )
    kek_id: Mapped[str] = mapped_column(Text, nullable=False)
    wrapped_dek: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    dek_nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    data_nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class IngestToken(Base):
    """Scoped bearer token authorizing push ingestion for one push source."""

    __tablename__ = "ingest_tokens"
    __table_args__ = (
        Index("ix_ingest_tokens_connection_id", "connection_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    connection_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    token_hint: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class IngestIdempotencyKey(Base):
    """Bounded TTL record ensuring push batch retries return the exact first outcome."""

    __tablename__ = "ingest_idempotency_keys"
    __table_args__ = (
        Index("ix_ingest_idempotency_keys_expires_at", "expires_at"),
    )

    token_id: Mapped[str] = mapped_column(
        Text, ForeignKey("ingest_tokens.id", ondelete="CASCADE"), primary_key=True
    )
    idempotency_key: Mapped[str] = mapped_column(Text, primary_key=True)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    response_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
