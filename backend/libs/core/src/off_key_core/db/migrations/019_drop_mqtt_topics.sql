-- mqtt_topics was used by the retired per-container MQTT proxy router;
-- nothing writes to it now. Drop the table cleanly.
DROP TABLE IF EXISTS mqtt_topics;
