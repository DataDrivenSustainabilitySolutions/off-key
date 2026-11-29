-- Designs are stored as schema 2 only, and their fingerprints are taken over
-- that form, so designs saved before cannot be read. They are removed with the
-- monitors, proposals and Dojo runs made from them. Catalogues, recordings,
-- alarms, step blocks and Dojo datasets with their labels and suites stay.
UPDATE deployment_maintenance SET monitors = '[]'::jsonb;
DELETE FROM monitoring_pipeline_activations;
DELETE FROM monitoring_pipeline_proposals;
UPDATE monitoring_pipeline_runs SET predecessor_run_id = NULL;
DELETE FROM monitoring_pipeline_runs;
DELETE FROM monitoring_pipeline_revisions;
DELETE FROM monitoring_pipelines;
DELETE FROM mqtt_topics;
DELETE FROM services;
DELETE FROM dojo_run_results;
DELETE FROM dojo_runs;
DELETE FROM dojo_studies;
