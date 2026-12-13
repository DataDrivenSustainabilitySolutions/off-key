-- Aberration v1.0.0 schema baseline. A fresh, empty database receives the
-- current schema from the ORM bootstrap and records this version first.
-- Pre-1.0 databases carry a retired migration history and are refused: they
-- are reset, not upgraded. Post-1.0 migrations follow this file in order.
SELECT 1;
