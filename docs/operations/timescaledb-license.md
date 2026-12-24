# TimescaleDB license

Which TimescaleDB features Aberration uses, their licensing terms, and migration paths if strict OSI-only PostgreSQL is required.

Aberration runs PostgreSQL 15 with the TimescaleDB Community image (`timescale/timescaledb:latest-pg15`) to store `telemetry`, `monitoring_evidence` and `anomalies` as daily-chunked hypertables.

## Features under the Timescale License (TSL)

Three automated storage policies rely on TimescaleDB Community Edition features governed by the Timescale License (TSL) rather than the Apache-2.0-only core:

- **Automated retention policies** (`add_retention_policy` / `policy_retention`) on `telemetry`, `monitoring_evidence`, `anomalies` and the `telemetry_1m` / `telemetry_1h` continuous aggregates.
- **Background jobs** (`add_job`) enforcing the optional `TELEMETRY_STORAGE_CAP_GB` ceiling (`off_key_storage_cap`).
- **Columnar chunk compression** (`timescaledb.compress` + `add_compression_policy`) on completed `telemetry` chunks older than `TELEMETRY_COMPRESS_AFTER_HOURS` (default `24`), segmented by `reading_id` and ordered by `timestamp DESC`.

## Licensing scope

The Timescale License imposes no node, storage or throughput limits on self-hosted or commercial internal/SaaS applications built *on top of* TimescaleDB; it restricts only offering TimescaleDB itself as a managed database-as-a-service (DBaaS).

## Operational trade-offs and OSI-only alternatives

- **Catch-up reads over compressed chunks:** a monitor recovering from an outage longer than `TELEMETRY_COMPRESS_AFTER_HOURS` reads compressed `telemetry` chunks transparently in `log_seq` order with identical results and slightly higher database CPU usage. Increase `TELEMETRY_COMPRESS_AFTER_HOURS` if multi-day replays are routine.
- **Running strictly under OSI-approved licenses:** replace the TSL background jobs and compression policy either by building/running TimescaleDB with `APACHE_ONLY=1` and scheduling external `drop_chunks` maintenance via cron/systemd, or by partitioning time-series tables natively with `pg_partman`.
