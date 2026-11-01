-- An investigation is a question answered with evidence; its record is a list
-- of entries that are only ever added, and a member reviews its conclusion.
CREATE TABLE IF NOT EXISTS dojo_investigations (
    id text PRIMARY KEY,
    question text NOT NULL,
    context text NOT NULL DEFAULT '',
    created_by integer REFERENCES users (id) ON DELETE SET NULL,
    created_by_agent text,
    created_by_agent_id integer,
    created_at timestamp with time zone NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_dojo_investigations_created ON dojo_investigations (created_at);
CREATE TABLE IF NOT EXISTS dojo_investigation_entries (
    id text PRIMARY KEY,
    investigation_id text NOT NULL REFERENCES dojo_investigations (id) ON DELETE CASCADE,
    position integer NOT NULL,
    kind text NOT NULL,
    text text NOT NULL,
    body jsonb NOT NULL,
    author text NOT NULL,
    created_by integer REFERENCES users (id) ON DELETE SET NULL,
    created_by_agent_id integer,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT uq_dojo_investigation_entry UNIQUE (investigation_id, position)
);
