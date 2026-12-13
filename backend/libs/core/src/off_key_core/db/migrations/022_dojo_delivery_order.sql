-- PR 3: Preserve committed delivery order (log_seq) and server receipt time
-- (received_at) on Dojo history datasets so incidents can be replayed in the
-- exact order live RADAR observed them.

ALTER TABLE dojo_dataset_points ADD COLUMN IF NOT EXISTS log_seq BIGINT;
ALTER TABLE dojo_dataset_points ADD COLUMN IF NOT EXISTS received_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS ix_dojo_points_series_log_seq
    ON dojo_dataset_points (series_id, log_seq)
    WHERE log_seq IS NOT NULL;
