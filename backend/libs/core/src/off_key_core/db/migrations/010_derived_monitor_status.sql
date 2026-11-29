-- A monitor is active until its stop completes, which desired_state and
-- stop_requested_at already record, so the stored flag goes.
ALTER TABLE services DROP COLUMN status;
