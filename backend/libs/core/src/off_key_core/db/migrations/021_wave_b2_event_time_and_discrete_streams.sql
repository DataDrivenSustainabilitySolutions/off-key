-- Wave B2: Distinct event_time vs receipt_time & first-class discrete/state streams.
-- Metadata-only nullable additions so migration succeeds safely on compressed
-- TimescaleDB hypertable chunks without chunk decompression or rewrites.

ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS received_at TIMESTAMPTZ;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS value_bool BOOLEAN;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS value_text TEXT;

ALTER TABLE collection_state ADD COLUMN IF NOT EXISTS event_time TIMESTAMPTZ;
