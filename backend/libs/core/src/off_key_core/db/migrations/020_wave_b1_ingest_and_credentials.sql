-- Wave B1: envelope-encrypted DB source credentials, scoped push ingest tokens,
-- and bounded push batch idempotency keys.

CREATE TABLE IF NOT EXISTS source_credentials (
    id TEXT PRIMARY KEY,
    protocol TEXT NOT NULL,
    kind TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    kek_id TEXT NOT NULL,
    wrapped_dek BYTEA NOT NULL,
    dek_nonce BYTEA NOT NULL,
    ciphertext BYTEA NOT NULL,
    data_nonce BYTEA NOT NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_source_credentials_protocol CHECK (protocol IN ('mqtt', 'http')),
    CONSTRAINT ck_source_credentials_kind CHECK (kind IN ('userpass', 'basic', 'bearer', 'header'))
);

CREATE TABLE IF NOT EXISTS ingest_tokens (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    token_hint TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_ingest_tokens_connection_id
    ON ingest_tokens (connection_id);

CREATE TABLE IF NOT EXISTS ingest_idempotency_keys (
    token_id TEXT NOT NULL REFERENCES ingest_tokens(id) ON DELETE CASCADE,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (token_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS ix_ingest_idempotency_keys_expires_at
    ON ingest_idempotency_keys (expires_at);
