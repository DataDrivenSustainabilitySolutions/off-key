-- A block names who saved it and, for a block an agent saves, the Dojo study
-- that tested its steps and what that study found.
ALTER TABLE monitoring_pipeline_blocks ADD COLUMN IF NOT EXISTS author TEXT;
ALTER TABLE monitoring_pipeline_blocks ADD COLUMN IF NOT EXISTS author_kind TEXT;
ALTER TABLE monitoring_pipeline_blocks ADD COLUMN IF NOT EXISTS agent_id INTEGER;
ALTER TABLE monitoring_pipeline_blocks ADD COLUMN IF NOT EXISTS study_id TEXT;
ALTER TABLE monitoring_pipeline_blocks ADD COLUMN IF NOT EXISTS evidence TEXT;
