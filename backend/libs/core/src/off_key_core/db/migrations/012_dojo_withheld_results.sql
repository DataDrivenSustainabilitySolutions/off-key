-- A Dojo result says whether the design's learning policy kept the detectors
-- from learning it.
ALTER TABLE dojo_run_results ADD COLUMN IF NOT EXISTS withheld BOOLEAN NOT NULL DEFAULT false;
