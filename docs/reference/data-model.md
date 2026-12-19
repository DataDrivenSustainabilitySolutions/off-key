# Data model

The tables behind the API: entities, relationships and time-series storage.

## Storage backbone

- Primary database: PostgreSQL with TimescaleDB.
- Time-series hypertables: `telemetry`, `anomalies`, and `monitoring_evidence`.
- Continuous aggregates `telemetry_1m` and `telemetry_1h` hold each reading's minimum, maximum, sum, count and first and last time per minute and per hour. Chart history over long ranges sums them instead of reading every row; ragged range ends and intervals finer than a minute still read `telemetry`. They refresh in the background, answer the newest buckets from the rows below, and follow the same retention.
- `TELEMETRY_RETENTION_DAYS` controls the retention window applied to telemetry, monitoring evidence and anomalies.
- `TELEMETRY_STORAGE_CAP_GB` optionally caps telemetry and monitoring evidence storage; the oldest completed daily chunks are dropped first.
- `TELEMETRY_COMPRESS_AFTER_HOURS` (default `24`) enables TimescaleDB columnar compression on completed `telemetry` chunks, segmented by `reading_id` and ordered by `timestamp DESC`.

## Core entities

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `users` | `id` | Identity, credentials, role, and verification state |
| `member_roles` | `id` | Named roles and the permissions each one grants |
| `agents` | `id` | Agents that sign in with a key: the name, a digest of the key and its last characters, what the key may start (`nothing`, `shadow` or `live`), and the member who created it. `name` is unique without regard to case. Deleting the row revokes the key. |
| `agent_owners` | `agent_id` | The member who made an agent key; only they hand it design conversations |
| `hosted_agents` | `agent_id` | Marks the agent the server runs itself as the hosted assistant; it has no key anyone holds and is not listed with the keys |
| `telemetry` | `(reading_id, timestamp)` | Recorded values of each catalogue reading over time (`value` for numbers, `value_bool` for booleans, `value_text` for text and identifiers), with `timestamp` (canonical event time), `received_at` (receipt time), and `log_seq` that monitors read the log by |
| `services` | `id` | Monitoring workload, topics, saved launch configuration, lifecycle, and operational stage |
| `deployment_maintenance` | `id` (singleton) | Durable release phase and monitor restart plan |
| `off_key_schema_migrations` | `version` | The schema baseline and the reviewed SQL migrations after it, with checksums and application times |
| `member_favorites` | `(user_id, kind, item_id)` | Catalogue devices, catalogue readings and monitors each member starred |
| `anomalies` | `(alarm_id, timestamp)` | Alarms, each with its own id and the catalogue readings it is about |
| `monitoring_evidence` | `(service_id, timestamp, sequence_number)` | Per-inference strategy evidence used by charts and alarms |
| `monitoring_evidence_clock` | `id = 1` | Durable watermark serializing evidence creation times, and alarm changes on evidence, through commit, so forward cursors cannot skip late commits |
| `alarm_notifications` | `alarm_id` | Alarms the alert recipients have not been emailed about yet, written with each alarm |
| `alarm_deletions` | `id` | Short-lived exact event selections and committed counts for confirmed, retryable bulk deletion |
| `remembered_sessions` | `token_hash` | Rotating remember-me refresh tokens grouped by session family |
| `revoked_access_tokens` | `token_hash` | Hashed access tokens revoked at logout, retained until their expiry |

### Catalogue and collection

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `system_configuration` | `id` (singleton) | Current saved catalogue document and its revision. A connection's `protocol` is `mqtt`, `http` or `push`; MQTT and HTTP readings store `timestamp_pointer` only when configured |
| `system_revisions` | `revision` | Every saved catalogue document, for conflict checks and history |
| `system_collection_configuration` | `id` (singleton) | Collection policy per reading plus ingress and collector status |
| `collection_state` | `reading_id` | Latest value of each collected reading since the collection was last applied (carrying both `event_time` and `received_at`; an older event that arrives late never replaces it), and whether it came from a retained snapshot. A device's `last_seen` is the newest live value of its readings |
| `source_credentials` | `id` | AES-256-GCM envelope-encrypted MQTT and HTTP source credentials (per-record DEK wrapped by operator KEK), plus non-secret display metadata |
| `ingest_tokens` | `id` | Source-scoped bearer tokens (`offkey_ingest_*`, stored only as SHA-256 digest and 4-char hint) authorizing `POST /v1/ingest*` writes for one `push` source |
| `ingest_idempotency_keys` | `(token_id, idempotency_key)` | Bounded 24-hour TTL cache recording normalized batch hashes and committed responses so push retries return the exact first outcome without duplicate writes |

### Pipelines and RADAR runtime

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `monitoring_pipelines` | `id` | Pipeline designs and templates with their editable draft |
| `monitoring_pipeline_revisions` | `id` | Immutable compiled revisions of a pipeline |
| `monitoring_pipeline_blocks` | `id` | Named chains of steps the composer copies into a design. `name` is unique, and no design, revision or run refers to a block |
| `monitoring_pipeline_proposals` | `id` | Designs an agent or a member handed to a member to decide on: the name and the reason, the design with its layout and bindings, the author, and the decision with who made it and what they answered. It holds the design itself and no foreign key, so it reads the same after a run, a service or the agent's key is gone |
| `monitor_records` | `id` | Who started or stopped each monitor and why: the author (an agent's name or a member's email), the rationale of a start in four short fields (what it watches, why this design, the evidence, its limits), the test behind it, and the note of a stop. Rows are only added, and the service id is no foreign key, so a monitor's history outlives it |
| `monitoring_pipeline_runs` | `id` | A revision bound to inputs and running as one monitoring service |
| `monitoring_pipeline_activations` | `id` | Idempotent activation requests and their phase through preflight, start and heartbeat |
| `monitoring_pipeline_run_events` | `id` | A run's lifecycle events (setup phases, stage changes, data gaps, worker crashes, end), kept after its service is purged |
| `radar_runtime_checkpoints` | `service_id` | Signed detector checkpoint for each running RADAR service |
| `radar_workloads` | `id` | What the RADAR pool runs: one row per monitor or preflight job, with its runtime, typed launch and memory limit, the control plane's `desired` intent, and the pool's report (`state`, the replica holding its lease and until when, attempts, exit code and the last ten crashes). A replica claims a row with a lease and runs it as a child process |

### Dojo

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `dojo_datasets` | `id` | A frozen dataset: name, origin (`csv` or `history`), provenance, size and time span |
| `dojo_dataset_series` | `id` | One named series of a dataset, with its unit and, for copies, the catalogue reading it came from |
| `dojo_dataset_points` | `(series_id, timestamp)` | The values; independent of `telemetry`, so retention never removes them |
| `dojo_dataset_labels` | `id` | A known problem on a dataset: an interval with a note; labels of one dataset never overlap. One added from a proposed label keeps its `rule` and `suggested_by_agent` |
| `dojo_pending_labels` | `id` | A label a member or an agent proposed, by a condition over the series or as an interval, with the `rule` that found it; waits for a member to add or dismiss it and scores no run |
| `dojo_runs` | `id` | One design replayed over one dataset: the bound configuration, status, progress, worker heartbeat and counts; a run created by an experiment carries its `experiment_id` |
| `dojo_run_results` | `(run_id, sequence)` | One detector result of a run: time, phase, score, threshold and alarm; for a run that compares calibration methods, `method_alarms` has one bit per method that would have alarmed |
| `dojo_experiments` | `id` | Designs × setting values × datasets, as runs: its name, its arms, grid, repeat keys and the run of every cell; its runs carry its `experiment_id` |
| `dojo_investigations` | `id` | A question answered with evidence: the question, its context and who opened it; an agent's keeps its name and id like a dataset |
| `dojo_investigation_entries` | `id` | One entry of an investigation's record, numbered in the order written and never changed: its kind, text, author and what it cites in `body` (an experiment, run, window, metric, objectives, pipeline proposal or verdict) |

### Chats

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `design_conversations` | `id` | A member working out a monitor with an agent: its title, the member, the agent that answers (the hosted assistant or a key), its `state` (`idle`, `waiting`, `working` or `failed`), the last `problem` and when the current reply started |
| `design_messages` | `id` | One message of a conversation, in order: who wrote it (`member` or `agent`) and its `parts`: text, readings, a design, a test, a proposal, choices, and in an agent's reply its steps and a component or replay it may read |

### Component library

| Entity | Primary key | Purpose |
| --- | --- | --- |
| `library_components` | `id` | One version of a Rust component, never changed: its id is the sha256 of its `name` and `source`; its `version` and `parent_id`, who wrote it, the chat it came from, its `stage` (`draft`, `tested`, `reviewed` or `live`), and once built its card, role, WebAssembly and its digest |
| `component_replays` | `id` | One replay of a version on recorded readings: the readings bound to its inputs, settings, time range, ticks, whether it passed, where it failed, and a `summary` of where it fired, its outputs and its fuel per tick |
| `component_promotions` | `id` | A move of a version to a later stage: to `tested` by a passing replay, or to `reviewed` for a `target` (`shadow` or `live`) under the policy `level`, waiting, approved or declined, with who asked and who decided |
| `component_policy_rules` | `id` | Who approves a review for one target, optionally for one role and one agent key: `ask` a member, a `reviewer` agent or `automatic`; the most specific rule decides and members are asked when none matches |

## Relationship highlights

- `users.role → member_roles.id`. `admin` (Administrator) and `user` (Member) are built in; `admin` always holds every permission, and a role cannot be deleted while a member holds it.
- `member_favorites.user_id → users.id`, removed with the member. `item_id` is a catalogue device id, a catalogue reading id or a monitor id by `kind` (`device`, `reading` or `monitor`), and is not a foreign key.
- `monitoring_evidence.service_id` identifies the monitoring service that produced the inference record.
- `monitoring_pipeline_run_events.run_id → monitoring_pipeline_runs.id`; a run also keeps `final_status`, the runtime status it ended with.
- `dojo_dataset_series.dataset_id → dojo_datasets.id`, deleted with the dataset. `dojo_dataset_points.series_id` names its series without a foreign key, which would slow large imports; the Dojo service deletes points with their dataset. `dojo_datasets.created_by → users.id` is cleared when the member is removed.
- `dojo_dataset_labels.dataset_id → dojo_datasets.id`, deleted with the dataset. `dojo_dataset_labels.created_by → users.id` is cleared when the member is removed. `dojo_pending_labels.dataset_id → dojo_datasets.id`, deleted with the dataset; its `created_by → users.id` is cleared when the member is removed, and an agent's keeps its name and id like a dataset.
- `dojo_runs.dataset_id → dojo_datasets.id`, deleted with the dataset, which is refused while one of its runs waits or runs. `dojo_runs.experiment_id → dojo_experiments.id` is cleared if an experiment row goes some other way; the Dojo service deletes an experiment's runs with it. `dojo_run_results.run_id` has no foreign key, like dataset points; the Dojo service deletes results with their run. `dojo_runs.created_by → users.id` is cleared when the member is removed.
- `agent_owners.agent_id → agents.id` and `agent_owners.member_id → users.id`, both deleted with their row.
- `hosted_agents.agent_id → agents.id`, deleted with the agent.
- `design_conversations.member_id → users.id`, deleted with the member; `agent_id → agents.id` is cleared when the key is deleted. `design_messages.conversation_id → design_conversations.id`, deleted with the conversation. A part names runs and proposals by id without a foreign key, so a message outlives them.
- `library_components.parent_id → library_components.id`, the version before; `agent_id → agents.id`, `member_id → users.id` and `conversation_id → design_conversations.id` are cleared when those go, and `author_name` stays. `component_replays` and `component_promotions` are deleted with their version; a promotion's `replay_id` is cleared with its replay. `component_policy_rules.agent_id → agents.id`, deleted with the key.
- `dojo_investigation_entries.investigation_id → dojo_investigations.id`, deleted with the investigation; what an entry cites in `body` has no foreign key, so the record outlives a deleted run and marks it missing. `created_by → users.id` on both is cleared when the member is removed.

## Time-series characteristics

### Telemetry

- Keyed by reading and time.
- `timestamp` is the canonical event time; `received_at` is when Aberration received the sample; `created` provides the ingestion-order cursor.
- Numeric readings store `value`; discrete readings store `value_bool` (`boolean`) or `value_text` (`text`, `identifier`). Continuous aggregates (`telemetry_1m`, `telemetry_1h`) filter `WHERE value IS NOT NULL` and summarize numeric readings only.
- `log_seq` is the row's position in the telemetry log, in commit order. Monitors read their streams by it (with an optional bounded `out_of_order_seconds` event-time reorder buffer) and replay from the position their checkpoint saved.
- Used by details views, charts, and monitoring input streams.

### Anomalies

- Stores detector type, value, value semantics, and `reading_ids`: the catalogue
  readings the alarm is about, in input order. Reporting queries match alarms
  that touch any chosen reading through a GIN index on that list.
- `alarm_id` is the alarm's public id, used by the API and by deletion.
- Deletion previews (`alarm_deletions`) each freeze
  the matching event IDs for ten minutes, so new arrivals cannot widen a reviewed
  selection. A successful deletion clears the IDs and retains its result for
  retries; subsequent previews remove expired records. Deleting a monitor's
  alarm also clears `alarm` on its evidence at that time once none of that
  monitor's alarms there remain, so charts stop drawing the alarm. That change
  takes a new creation time from the watermark, so open charts read it again.
- Monitor alarms carry their originating `service_id`, so independent monitors can
  report alarms on the same readings at the same time. `(service_id, timestamp,
  readings_key)` is unique, where `readings_key` is a hash of `reading_ids` that fits the index however many readings an alarm names, so retrying one monitor's result remains idempotent. The API returns this ID for exact chart
  attribution; manually created events return `null`. Monitor IDs are retained
  after monitor deletion, alongside their evidence and alarms.
- Every alarm, raised by a monitor or recorded by hand, is stored together with a
  row in `alarm_notifications`, in one transaction; a retried result stores and
  queues nothing twice. The control role sends what is queued to
  `ANOMALY_ALERT_RECIPIENTS` in one email a minute and then removes it. A failed
  email keeps the rows and is tried again after a minute, doubling up to an hour;
  rows unsent after a day are dropped. The public demo drops them without email.

### Monitoring evidence

- Records `strategy`, `model_type`, the catalogue `reading_ids` the observation was formed from with each one's input timestamp, threshold, and alarm state.
- Static-baseline rows carry a conformal `p_value`; adaptive-stream rows carry an `anomaly_score`.
- E-process and restarted-martingale fields preserve tracker evidence where the selected strategy produces it.
- `tracker_results` holds additional tracker-specific results.
- `detector_results` lists, for a design that combines detectors, each detector's
  `detector_id`, `score` and `surprise`; `p_value` or `anomaly_score` holds the
  combined value. It is empty for a single detector.
- `detector_inputs` lists the features each detector scored, after every step
  before it, as `{"detector_id", "inputs": {feature: value}}`. A single
  detector's entry has no `detector_id`. Values that are not finite are `null`,
  and at most 64 features per detector are kept. Charts show them as **Detector
  inputs**.
- `forecasts` lists what each forecaster step expected of the observation, as
  `{"detector_id", "target", "slot", "lead", "expected", "lower", "upper"}`.
  `target` names the feature as in `detector_inputs`, and `slot` is the reading
  it is when no step changed its values. `lower` and `upper` are the calibrated
  interval around the forecast, in the feature's units; both are `null` when the
  step has no boundary of its own. Charts draw the forecast and the interval
  around the feature in **Detector inputs**. Designs without a forecaster step
  have none.
  Each entry can additionally carry `issued`, the forecast produced after
  learning that observation: `issued_at`, `origin_step`, `origin_time`,
  `time_basis`, `step_seconds`, and up to 64 real `points`. Each point has `lead`,
  `target_step`, `target_time`, `expected`, `lower` and `upper`. Target time is
  nullable; `estimated_cadence` explicitly identifies a projection from recent
  observation timing. Only the detector's calibrated lead has bounds, using
  the boundary at issuance. `issued: null` means no new forecast was available.
- `muted` is true when the detection rule fired and a Mute alarms step kept the
  alarm from being raised; `alarm` is then false and no alarm is stored. A
  martingale tracker says the same of its own crossing as `alarm_muted` in
  `tracker_results`.

### Monitoring workload intent

- `services.desired_state` records whether the controller wants a worker running,
  stopped, or deleted. `lifecycle_version` fences delayed workload starts.
- The row and sensor claim commit before the `radar_workloads` row is written.
  `workload_id` holds that row's id and is empty while a start is pending;
  `launch_config`, `config_fingerprint` and `collection_fingerprint` identify its
  validated inputs.
- Reconciliation matches workload rows by service, configuration and lifecycle
  version. Stop or delete persists intent first, and the claim is released only
  after the RADAR pool reports that the child ended.

## Data access paths

- Frontend → API (domain services in process) → database.
- TACTIC (core's `control` role) reads and writes through the same services in the background.
- The direct collector (core's `ingest` role) and push ingest write telemetry through the shared telemetry sink.
- RADAR writes monitoring evidence and anomalies.
- Core's `migrate` role (part of `--role all`) initializes the current schema and exposes schema readiness at `/ready/schema`. Startup does
  not migrate historical development schemas. An obsolete table shape fails
  readiness without rewriting existing data; use a fresh development database.
  Current tables, indexes, identity synchronization, and TimescaleDB policies are
  owned by `off_key_core.db.models` and `off_key_core.db.schema`.
- Production runs the packaged migration CLI before starting the target writers.
  Migrations and checksum records commit in one PostgreSQL transaction under a
  migration lock. See [Production deployment](../operations/production.md).

## Related pages

- [Architecture](../development/architecture.md)
- [Backend API](backend-api.md)
- [Environment variables](environment-variables.md)
