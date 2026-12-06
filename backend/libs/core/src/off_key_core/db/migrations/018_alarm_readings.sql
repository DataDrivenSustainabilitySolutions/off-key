-- Alarms and monitor evidence name the catalogue readings they are about
-- instead of an entity and reading keys, and each alarm carries its own public
-- id, so anomaly_identity is gone. Stored alarms and evidence are dropped;
-- startup recreates the tables and hypertables from the models.
DROP TRIGGER IF EXISTS trg_anomaly_identity_sync ON anomalies;
DROP FUNCTION IF EXISTS off_key_sync_anomaly_identity();
DROP TABLE IF EXISTS anomaly_identity;
DROP TABLE IF EXISTS anomalies CASCADE;
DROP TABLE IF EXISTS monitoring_evidence CASCADE;
DELETE FROM alarm_deletions;
