# Data model

PostgreSQL and TimescaleDB tables, relationships and time-series storage rules behind the API.

## Storage backbone

- **Database engine:** PostgreSQL 15 with TimescaleDB.
- **Daily-chunked hypertables:** `telemetry`, `monitoring_evidence` and `anomalies`.
- **Continuous aggregates:** `telemetry_1m` and `telemetry_1h` maintain per-minute and per-hour `min`, `max`, `sum`, `count` and first/last timestamps for numeric readings (`WHERE value IS NOT NULL`), refreshing automatically in the background while serving unmaterialized recent tails in real time.
- **Retention, caps and compression:** `TELEMETRY_RETENTION_DAYS` (default `14`) governs automated retention across all hypertables and continuous aggregates; optional `TELEMETRY_STORAGE_CAP_GB` drops oldest completed daily chunks when telemetry + evidence exceed the byte ceiling; and `TELEMETRY_COMPRESS_AFTER_HOURS` (default `24`) enables columnar compression on completed `telemetry` chunks (`segmentedby = reading_id`, `orderby = timestamp DESC`).

## Core entities

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `users` | `id` | Member accounts, password hashes, assigned role, active status and session version |
| `member_roles` | `id` | Built-in (`admin`, `user`) and custom roles with their granted permissions |
| `agents` | `id` | Agent keys (`offkey_…`): unique case-insensitive `name`, key SHA-256 digest, trailing hint, monitor-start grant (`nothing`, `shadow`, `live`) and creator |
| `agent_owners` | `agent_id` | Member creator linkage for an agent key |
| `hosted_agents` | `agent_id` | Identifies the internal server-run chat assistant agent record (holds no external bearer key) |
| `telemetry` | `(reading_id, timestamp)` | Recorded time-series values (`value` float, `value_bool` boolean, `value_text` string/identifier) with canonical event `timestamp`, server `received_at` and monotonic commit-order `log_seq` |
| `services` | `id` | Monitor records: watched inputs, launch configuration (including pinned `component_graph`), desired lifecycle state and operational health projection |
| `deployment_maintenance` | `id` (singleton) | Durable Swarm release maintenance fence and monitor restart ledger |
| `off_key_schema_migrations` | `version` | Applied schema baseline (`000_baseline.sql`) and numbered SQL migrations with SHA-256 checksums and timestamps |
| `member_favorites` | `(user_id, kind, item_id)` | Per-member pinned catalogue devices, readings and monitors |
| `anomalies` | `(alarm_id, timestamp)` | Live and manual alarms with `reading_ids` (GIN-indexed), originating `service_id`, detector/silence type and numeric value |
| `monitoring_evidence` | `(service_id, timestamp, sequence_number)` | Per-tick monitor evaluation evidence: input timestamps, port outputs, score, threshold, forecast bands, sensor attributions and alarm/muted flags |
| `monitoring_evidence_clock` | `id = 1` | Singleton commit-order watermark serializing evidence `created` timestamps so live chart cursors never skip out-of-order commits |
| `alarm_notifications` | `alarm_id` | Outbox queue written transactionally with `anomalies` for once-per-minute alert email batching |
| `alarm_deletions` | `id` | Short-lived (10-minute) frozen event-ID selections and committed counts for retry-safe two-phase bulk alarm deletion |
| `remembered_sessions` | `token_hash` | Rotating `Remember this device` refresh tokens grouped by session family |
| `revoked_access_tokens` | `token_hash` | Hashed JWTs explicitly revoked on sign-out, retained until natural token expiry |

### Catalogue and collection

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `system_configuration` | `id` (singleton) | Active `aberration-system` catalogue document (`mqtt`, `http` and `push` connections, devices, readings, collections) and revision number |
| `system_revisions` | `revision` | Append-only history of saved catalogue documents for optimistic concurrency and auditing |
| `system_collection_configuration` | `id` (singleton) | Hierarchical and leaf recording policies plus collector status diagnostics |
| `collection_state` | `reading_id` | Latest observed value, `event_time`, `received_at` and retained-snapshot flag per collected reading (drives device `online` and `last_seen`) |
| `source_credentials` | `id` | AES-256-GCM envelope-encrypted MQTT and HTTP credentials (per-row DEK wrapped by operator KEK) plus non-secret display metadata |
| `ingest_tokens` | `id` | Source-scoped push bearer tokens (`offkey_ingest_*`, SHA-256 digest and 4-char hint) authorizing `POST /v1/ingest*` for one `push` connection |
| `ingest_idempotency_keys` | `(token_id, idempotency_key)` | 24-hour TTL cache storing canonical payload hashes and committed push responses for idempotent client retries |

### Pipelines and RADAR runtime

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `monitoring_pipelines` | `id` | Saved component graphs (`/v1/components/graphs`) and pipeline definitions |
| `monitoring_pipeline_revisions` | `id` | Immutable compiled pipeline revision snapshots |
| `monitor_records` | `id` | Append-only start/stop provenance per monitor (author member or agent, four-field rationale, test reference and stop note; retained without a cascade FK so history outlives monitor deletion) |
| `monitoring_pipeline_runs` | `id` | Bound execution run records linking a monitor launch to its input metadata and terminal status |
| `monitoring_pipeline_activations` | `id` | Idempotent activation state records tracking preflight, retirement and first healthy heartbeat |
| `monitoring_pipeline_run_events` | `id` | Chronological lifecycle events per run (phase transitions, coverage gaps, crashes, shutdown) |
| `radar_runtime_checkpoints` | `service_id` | HMAC-SHA256-signed, signature-fenced monitor snapshot containing `aberration-host` node keyframes, `log_seq` position and per-reading watermarks |
| `radar_workloads` | `id` | Leased worker-pool rows: runtime pin, typed `MonitorLaunch` / `PreflightLaunch`, memory cap, `desired` state (`run` / `stop`), lease holder/expiry, attempt counters and crash diagnostics |

### Dojo

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `dojo_datasets` | `id` | Frozen dataset metadata: name, origin (`csv`, `history` or fault-injected copy), `source` (including `labels_hidden` and `faults`), point counts and time span |
| `dojo_dataset_series` | `id` | Named series within a dataset, unit and optional source `reading_id` provenance |
| `dojo_dataset_points` | `(series_id, timestamp)` | Immutable series points stored independently of `telemetry` retention |
| `dojo_dataset_labels` | `id` | Confirmed non-overlapping anomaly intervals (`start_at`, `end_at`, `note`, optional `rule` and `suggested_by_agent`) |
| `dojo_pending_labels` | `id` | Candidate anomaly intervals proposed by rules or agents awaiting member acceptance or dismissal |

### Chats

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `design_conversations` | `id` | Member chat threads: title, owning `member_id`, responder (`hosted_agents` or `agents`), `state` (`idle`, `waiting`, `working`, `failed`) and last `problem` |
| `design_messages` | `id` | Ordered conversation messages (`member` or `agent`) storing structured JSON `parts` (text, readings, references, steps, component/replay/graph cards, choices) |

### Component library

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `library_components` | `id` | Content-addressed (`sha256(name, source)`) immutable Rust component versions: `version`, `parent_id`, author, `stage` (`draft`, `tested`, `reviewed`, `live`), validated card, compiled `.wasm` bytes and binary digest |
| `component_replays` | `id` | Single-component sandbox replay records: bound inputs, settings, time window, tick count, pass/failure details, firing summary and fuel metrics |
| `component_promotions` | `id` | Stage transitions: automatic `tested` promotion on passing replay, and `shadow` / `live` review requests (`waiting`, `approved`, `declined`) with requester, decider and notes |
| `component_policy_rules` | `id` | Specificity-ranked promotion rules matching `(target, optional role, optional agent_id)` to approval level `ask`, `reviewer` or `automatic` |

## Key relationships and cascade rules

- **Accounts & roles:** `users.role → member_roles.id` (assigned roles cannot be deleted). Removing a disabled member cascades `member_favorites`, `remembered_sessions`, `agent_owners` and `design_conversations`, while nulling `created_by` / `member_id` on shared `dojo_datasets`, `dojo_dataset_labels`, `dojo_pending_labels` and `library_components` (preserving `author_name`).
- **Agent keys:** revoking (`DELETE`) an `agents` row cascades `agent_owners` and matching `component_policy_rules` while nulling `agent_id` on `design_conversations` and `library_components` so historical conversations, components and running monitors remain intact.
- **Datasets:** deleting a `dojo_datasets` row cascades `dojo_dataset_series`, `dojo_dataset_labels` and `dojo_pending_labels`, and deletes `dojo_dataset_points` in the Dojo service (`dojo_dataset_points.series_id` omits a row-level foreign key to keep multi-million-row CSV imports fast).
- **Components:** `library_components.parent_id` forms a version chain; `component_replays` and `component_promotions` cascade with their component version.

## Time-series details

### `telemetry`

- Uniquely keyed by `(reading_id, timestamp)`; duplicate writes are ignored (`ON CONFLICT DO NOTHING`).
- `log_seq` is assigned under a commit-order advisory lock so RADAR readers polling `WHERE log_seq > :last_seq ORDER BY log_seq` never miss late-committing transactions.

### `monitoring_evidence`

- Stores `strategy` (`component_graph`), `reading_ids`, `input_timestamps`, `anomaly_score`, `threshold`, `alarm` and `muted`.
- `detector_inputs` captures per-tick port values (up to 64 features, non-finite values serialized as `null`).
- `detector_results` stores per-detector scores and—for multivariate scorers such as `window-scorer@0.1.0`—normalized `attributions` (`[{"target": reading_id, "score": float, "share": float}]`).
- `forecasts` stores evaluated forecast intervals (`expected`, `lower`, `upper`, `lead`, `slot`) plus `issued` forward trajectories (up to 64 look-ahead steps with `estimated_cadence` target timestamps).
- When a monitor runs in **shadow** mode (or a post-processing step mutes an event), `muted` is `true`, `alarm` is `false` and no `anomalies` row is written.

### `anomalies` and `alarm_notifications`

- `(service_id, timestamp, readings_key)` (where `readings_key` hashes `reading_ids`) guarantees idempotent monitor alarm persistence across crash replays; manual alarms carry `service_id = NULL`.
- Deleting a monitor's alarm clears `monitoring_evidence.alarm` at that timestamp and advances `monitoring_evidence_clock` so open browser charts refresh automatically.
- `core`'s `control` role drains `alarm_notifications` once per minute into a batched email to `ANOMALY_ALERT_RECIPIENTS` (exponential backoff from 1 minute to 1 hour on SMTP errors; entries older than 24 hours are dropped; suppressed in `DEMO_MODE`).

## Schema ownership and least-privilege roles

- `off_key_core.db.models` and `off_key_core.db.schema` own ORM bootstrap for empty databases; `off_key_core.db.migrate` applies numbered SQL migrations to existing databases under an advisory lock.
- `off_key_core.db.roles` provisions `aberration_core` (schema owner, non-superuser) for `core` and `aberration_radar` (row-level read/write on runtime tables only, denied access to `users`, `remembered_sessions`, `agents`, `source_credentials` and `ingest_tokens`) for `mqtt-radar`.

## Related pages

- [Architecture](../development/architecture.md)
- [Backend API](backend-api.md)
- [Environment variables](environment-variables.md)
