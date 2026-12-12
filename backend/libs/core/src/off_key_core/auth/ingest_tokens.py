"""Scoped push ingest tokens: generated once, stored only as SHA-256 digests."""

import secrets
from hashlib import sha256

INGEST_TOKEN_PREFIX = "offkey_ingest_"


def new_ingest_token() -> str:
    """Create a fresh scoped ingest bearer token."""
    return INGEST_TOKEN_PREFIX + secrets.token_urlsafe(32)


def is_ingest_token(credential: str) -> bool:
    """True when the bearer credential carries the scoped ingest token prefix."""
    return credential.startswith(INGEST_TOKEN_PREFIX)


def ingest_token_digest(token: str) -> str:
    """SHA-256 hex digest persisted in ingest_tokens.token_hash."""
    return sha256(token.encode("utf-8")).hexdigest()


def ingest_token_hint(token: str) -> str:
    """Trailing four characters for operator identification without leaking the secret."""
    return token[-4:]
