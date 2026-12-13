-- Monitors name what they are now: a RADAR workload row, a service name and
-- the telemetry topics they watch, not a Docker container and MQTT topics.
-- Saved launches and release snapshots carry the same keys, so they are
-- rewritten too; a launch keeps every other key unchanged.
ALTER TABLE services RENAME COLUMN container_id TO workload_id;
ALTER TABLE services RENAME COLUMN container_name TO service_name;
ALTER TABLE services RENAME COLUMN mqtt_topic TO topics;
ALTER TABLE services RENAME CONSTRAINT services_container_id_key TO services_workload_id_key;
ALTER TABLE services RENAME CONSTRAINT services_container_name_key TO services_service_name_key;

CREATE FUNCTION pg_temp.renamed_launch(launch jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN jsonb_typeof(launch) IS DISTINCT FROM 'object' THEN launch
        ELSE (launch - 'container_name' - 'mqtt_topics')
            || CASE WHEN launch ? 'container_name'
                THEN jsonb_build_object('service_name', launch -> 'container_name')
                ELSE '{}'::jsonb END
            || CASE WHEN launch ? 'mqtt_topics'
                THEN jsonb_build_object('topics', launch -> 'mqtt_topics')
                ELSE '{}'::jsonb END
    END
$$;

UPDATE services
SET launch_config = pg_temp.renamed_launch(launch_config::jsonb)::json
WHERE launch_config IS NOT NULL;

UPDATE monitoring_pipeline_activations
SET launch_config = pg_temp.renamed_launch(launch_config);

UPDATE monitoring_pipeline_runs
SET launch_config = pg_temp.renamed_launch(launch_config);

UPDATE deployment_maintenance
SET monitors = (
    SELECT coalesce(jsonb_agg(
        monitor
        || CASE WHEN monitor ? 'config'
            THEN jsonb_build_object('config', pg_temp.renamed_launch(monitor -> 'config'))
            ELSE '{}'::jsonb END
        || CASE WHEN monitor ? 'previous_config'
            THEN jsonb_build_object(
                'previous_config', pg_temp.renamed_launch(monitor -> 'previous_config')
            )
            ELSE '{}'::jsonb END
        ORDER BY position
    ), '[]'::jsonb)
    FROM jsonb_array_elements(monitors) WITH ORDINALITY AS item(monitor, position)
)
WHERE jsonb_typeof(monitors) = 'array';
