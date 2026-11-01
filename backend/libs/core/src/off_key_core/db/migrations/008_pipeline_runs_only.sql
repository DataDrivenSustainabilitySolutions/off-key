-- Every monitor runs a pipeline. Monitors from before pipelines, kept as a run
-- without an execution or a service without any run, are removed with their
-- run history.
UPDATE monitoring_pipeline_runs SET predecessor_run_id = NULL
WHERE predecessor_run_id IN (
    SELECT id FROM monitoring_pipeline_runs
    WHERE execution IS NULL OR revision_id IS NULL
);
DELETE FROM monitoring_pipeline_runs
WHERE execution IS NULL OR revision_id IS NULL;
DELETE FROM mqtt_topics topic
WHERE NOT EXISTS (
    SELECT 1 FROM monitoring_pipeline_runs run WHERE run.service_id = topic.service_id
);
DELETE FROM services service
WHERE NOT EXISTS (
    SELECT 1 FROM monitoring_pipeline_runs run WHERE run.service_id = service.id
);
ALTER TABLE monitoring_pipeline_runs
    ALTER COLUMN execution SET NOT NULL,
    ALTER COLUMN revision_id SET NOT NULL;
