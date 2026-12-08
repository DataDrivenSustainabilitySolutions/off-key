# TimescaleDB license and compression

aberration uses PostgreSQL with the TimescaleDB community image
(`timescale/timescaledb:latest-pg15`) to store telemetry, monitoring evidence,
and alarms as daily-chunked hypertables.

## Features under the Timescale License (TSL)

Three managed storage features rely on TimescaleDB's Timescale License (TSL)
community extension rather than the Apache-2.0-only subset:

- **Native retention policies** (`add_retention_policy` / `policy_retention`)
  on `telemetry`, `monitoring_evidence`, `anomalies`, and continuous aggregates.
- **Background jobs** (`add_job`) for the optional storage cap
  (`off_key_storage_cap`).
- **Columnar compression** (`timescaledb.compress` + `add_compression_policy`)
  on `telemetry`, segmented by `reading_id` and ordered by `timestamp DESC`.

## How the TSL differs from EMQX's BSL

Unlike EMQX 5.9+'s BSL 1.1 license (see
[EMQX version and license](emqx-license.md)), the Timescale License places no
node or throughput cap on self-hosted or commercial application deployments. It
only prohibits offering TimescaleDB itself as a competing hosted
database-as-a-service (DBaaS).

## Trade-offs and exit routes

- **Replay performance on compressed chunks:** Monitors catching up on an outage
  older than `TELEMETRY_COMPRESS_AFTER_HOURS` (default `24`) read from
  compressed chunks. Results stay identical in `log_seq` order, at slightly
  higher CPU cost; raise `TELEMETRY_COMPRESS_AFTER_HOURS` if multi-day replays
  are routine.
- **If strict OSI-only PostgreSQL becomes required:** Replace the TSL job and
  compression policies either by running TimescaleDB in Apache-2.0 mode with
  external scheduled `drop_chunks` calls, or by partitioning tables with
  `pg_partman`.
