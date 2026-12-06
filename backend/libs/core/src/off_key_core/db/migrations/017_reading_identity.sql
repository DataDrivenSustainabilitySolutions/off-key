-- Telemetry and the latest-value cache are keyed by catalogue reading id instead
-- of an entity and reading key, and the chargers and collection_bindings tables
-- are gone. Stored telemetry is dropped; startup recreates the tables, the
-- hypertable and its rollups from the models.
DROP MATERIALIZED VIEW IF EXISTS telemetry_1h CASCADE;
DROP MATERIALIZED VIEW IF EXISTS telemetry_1m CASCADE;
DROP TABLE IF EXISTS telemetry CASCADE;
DROP TABLE IF EXISTS collection_state;
DROP TABLE IF EXISTS collection_bindings;
DROP TABLE IF EXISTS chargers;
