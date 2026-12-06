-- A workload carries one typed launch, handed to its child on standard input,
-- instead of environment strings. Rows from before cannot run in the new image;
-- the release restarts every active monitor with a new workload.
DELETE FROM radar_workloads;
ALTER TABLE radar_workloads DROP COLUMN IF EXISTS environment;
ALTER TABLE radar_workloads ADD COLUMN IF NOT EXISTS launch JSONB NOT NULL;
