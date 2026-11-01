-- An experiment replays designs over suites with settings varied, one study
-- per cell; its studies name it and take one place in the run queue together.
CREATE TABLE IF NOT EXISTS dojo_experiments (
    id text PRIMARY KEY,
    name text NOT NULL,
    description text NOT NULL DEFAULT '',
    config jsonb NOT NULL,
    created_by integer REFERENCES users (id) ON DELETE SET NULL,
    created_by_agent_id integer,
    created_at timestamp with time zone NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_dojo_experiments_created ON dojo_experiments (created_at);
ALTER TABLE dojo_studies ADD COLUMN IF NOT EXISTS experiment_id text
    REFERENCES dojo_experiments (id) ON DELETE SET NULL;
