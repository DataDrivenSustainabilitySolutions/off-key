# Backend API

The HTTP API under `/v1`, its `/v1/mcp` Model Context Protocol server, authentication rules and error model.

## Base URLs

| Service | Local base URL | Interactive OpenAPI UI |
| --- | --- | --- |
| Core API | `http://localhost:8000/v1` | `http://localhost:8000/docs` |

Deployed installations serve the gateway behind `/api` on the dashboard origin (`--root-path /api`), publishing the OpenAPI schema at `/api/openapi.json` and the interactive reference at `/api/docs`.

Every operation in `/api/openapi.json` carries a unique `operationId`, a plain-language summary, typed response schemas and explicit `bearerAuth` security declarations (enforced by `backend/tests/contracts/test_gateway_openapi.py`), allowing SDK generators and AI agents to consume the schema directly.

## Authentication overview

| Endpoint group | Credential | Access rule |
| --- | --- | --- |
| Authentication (`/v1/auth/*`) | None (or session cookie on `/refresh` and `/logout`) | Public |
| Demo status (`GET /v1/demo`) | None | Public capability check (contains no secrets) |
| Catalogue, devices, readings, monitors, alarms, datasets, chats, components | `Authorization: Bearer <member-jwt>` | Active, verified member; mutations (and Dojo reads) check role permissions |
| Agent-enabled `/v1/*` routes and `/v1/mcp` | `Authorization: Bearer offkey_…` | Permitted only on operations marked `x-agent-access` in OpenAPI |
| Push ingestion (`POST /v1/ingest*`) | `Authorization: Bearer offkey_ingest_…` | Scoped exclusively to one `push` catalogue source |
| Health and readiness (`/health`, `/ready*`) | None | Operational container probes outside `/v1` |

An installation running in [public demo](../operations/public-demo.md) mode (`DEMO_MODE=true`) additionally permits unauthenticated requests on an explicit read-only allowlist while rejecting all guest writes.

## Gateway API — `/v1`

### Public demo status

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| `GET` | `/demo` | Public-access capability and data-source attribution (`enabled: false` on standard installations) | Public |

### Authentication

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `POST` | `/auth/accept-invitation` | Activate an invited member account | Body: `token`, `password` |
| `POST` | `/auth/login` | Authenticate, mint a short-lived JWT and set the `HttpOnly` refresh cookie (`expires_in` and `session_expires_in` in seconds) | Body: `email`, `password`, optional `remember_me` (`30` days vs `12` hours) |
| `POST` | `/auth/password-reset` | Email a reset link if the account exists (returns identical response either way) | Body: `email` |
| `POST` | `/auth/password-reset/confirm` | Set a new password using a valid reset token | Body: `token`, `new_password` |
| `POST` | `/auth/refresh` | Mint a fresh JWT from the session cookie (rotates cookie daily without extending absolute expiry; `401` clears cookie) | Session cookie |
| `POST` | `/auth/logout` | Revoke the active bearer token and remembered session, then clear the cookie | Bearer token and/or session cookie |

```http
POST /v1/auth/login
Content-Type: application/json

{"email":"user@example.com","password":"<user-password>"}
```

```json
{
  "access_token": "<bearer-token>",
  "token_type": "bearer",
  "expires_in": 1800,
  "member_id": 7,
  "session_expires_in": 43200
}
```

### Membership

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| `GET` | `/me` | Current member profile, role and effective permissions | Active member |
| `GET` | `/members` | List organization members | `manage_members` |
| `POST` | `/invitations` | Send or resend an email invitation (`email`, `role`) | `manage_members` |
| `PATCH` | `/members/{member_id}` | Update `role`, `is_active` or both | `manage_members` |
| `DELETE` | `/members/{member_id}` | Permanently remove a disabled member and their private favourites/sessions (`204`; `409` if still active) | `manage_members` |
| `GET` | `/permissions` | List all assignable role permissions with descriptions | Active member |
| `GET` | `/roles` | List roles, permissions and member counts | Active member |
| `POST` | `/roles` | Create a custom role (`name`, `permissions`) | `manage_members` |
| `PATCH` | `/roles/{role_id}` | Rename a custom role or replace its permissions | `manage_members` |
| `DELETE` | `/roles/{role_id}` | Delete an unassigned custom role (`204`) | `manage_members` |
| `GET` | `/agents` | List agent keys with trailing key hints and start grants | `manage_members` |
| `POST` | `/agents` | Create an agent key (`name`, optional `starts`: `nothing`, `shadow` or `live`); returns raw `key` once | `manage_members` |
| `PATCH` | `/agents/{agent_id}` | Update an agent key's `starts` grant | `manage_members` |
| `DELETE` | `/agents/{agent_id}` | Revoke an agent key immediately (`204`); monitors it started keep running | `manage_members` |
| `GET` | `/agents/me` | Return the authenticated agent key's profile and `starts` grant | Agent key |

Active members hold five possible role permissions: `manage_sources`, `manage_monitors`, `manage_alarms`, `use_dojo` and `manage_members`. Built-in roles `admin` (Administrator, permanently holding all permissions) and `user` (Member) cannot be deleted, and any mutation that would leave no active member with `manage_members` returns `409`. See [Single organization](../single-organization.md).

#### Agent key authorization (`x-agent-access`)

Agent keys (`offkey_…`, excluding `offkey_ingest_…`) carry no member role. Every operation they may call is marked in OpenAPI with `x-agent-access` (enforced by `test_access_matrix.py`):

- **`any` (`OPEN_TO_AGENTS`):** callable by any valid agent key. Covers reading devices, readings, profiles, measurements, monitors, evidence, alarms, component library versions, host models, saved graphs and Dojo datasets (with [holdout labels](../user-guide/dojo.md#holdout-labels-for-agent-evaluation) stripped when `labels_hidden` is true); compiling and replaying custom WebAssembly components and multi-node graphs; downloading host-model weights; creating/exporting/fault-injecting Dojo datasets and proposing pending labels (deleting only datasets the key itself created); requesting component reviews; and reading/replying to chats assigned to the key.
- **`start` (`STARTS_SERVICES`):** callable only when the key's `starts` grant is `shadow` or `live`. Covers `POST /monitors/component-graph` (keys with `starts: "shadow"` receive `403` unless `shadow: true`) and `POST /monitors/{monitor_id}/stop` (permitted **only** on shadow monitors started by the exact same agent key, with a non-empty `note`).

All other endpoints return `403` to agent keys, including stopping/renaming/deleting live monitors, approving component reviews, editing promotion policies, deleting saved graphs, and mutating sources, credentials, push tokens, confirmed labels, alarms, members, roles or keys.

### Devices and measurements

Devices and readings are addressed by their stable catalogue IDs (`devices[].id` and `readings[].id` from `GET /v1/catalogue`).

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/devices` | List catalogue devices with `reading_ids`, `online` and `last_seen` | Query: optional `active` |
| `GET` | `/devices/{device_id}/readings` | List catalogue readings belonging to one device | Path: `device_id` |
| `GET` | `/readings/{reading_id}/measurements` | Raw recorded values (`float`, `bool` or `str` with `timestamp` event time and `received_at` receipt time) | Query: `limit`, cursor fields, `paginated` |
| `GET` | `/readings/{reading_id}/measurements/buckets` | Windowed history as epoch-aligned bucket averages/ranges (`view=auto`), spike-preserving raw samples (`view=raw`), or legacy extrema | Query: `start`, `end`, `buckets` (`10–2000`, default `600`), optional `view`, `window_ms` |
| `GET` | `/readings/{reading_id}/profile` | Statistical summary of cadence, coverage, range, daily/weekly rhythm, noise and autocorrelation | Query: `days` (`1–90`, default `14`) |

#### Bucketed history and measurement cursors

- **`GET /readings/{reading_id}/measurements/buckets`:** with `view=auto`, dense spans return epoch-aligned bucket means (`minimum`, `maximum`, `count`, `start`, `end`), falling back to raw samples over sparse spans. `view=raw` returns original points across the range (downsampling ultra-dense ranges to first, last, min and max per pixel column `column_ms` so spikes are never lost). Boolean readings always return raw `0.0` / `1.0` transitions.
- **Measurement cursors (`GET /readings/{reading_id}/measurements`):** pass `after_timestamp` for historical event-time pagination, or `after_created` + `after_event_timestamp` together for live ingestion-order streaming (never mix both cursor styles).

#### Statistical reading and dataset profiles

`GET /v1/readings/{reading_id}/profile?days=14` summarizes a reading in two bounded database queries without streaming millions of points to the client:

| Field | Meaning |
| --- | --- |
| `first`, `last`, `minimum`, `maximum` | Time span and value extrema across the window |
| `coverage`, `longest_outage_seconds` | Fraction of `bucket_seconds` intervals containing data (`0–1`) and longest gap |
| `daily_rhythm`, `weekly_rhythm` | Share of variance explained by hour-of-day (`>= 2` days) and weekday + hour (`>= 14` days) |
| `level_change` | Mean shift from first day to last day, in reading spreads |
| `recent.interval_seconds`, `recent.interval_p90_seconds` | Median and 90th-percentile inter-arrival time across up to 5,000 newest points |
| `recent.gaps`, `recent.longest_gap_seconds` | Count and max duration of pauses exceeding 5× the typical interval |
| `recent.mean`, `recent.spread`, `recent.median`, `recent.p05`, `recent.p95` | Recent distribution moments and quantiles |
| `recent.typical_change`, `recent.flat_share`, `recent.longest_flat_seconds` | Step-to-step volatility and constant-value stretches |
| `recent.distinct`, `recent.levels` | Distinct value count (plus exact values when `<= 10`) |
| `autocorrelation` | Two-scale ACF/PACF grid (recent fine cadence and full-window buckets) reporting `suggested_lags`, `seasons` and `persistent` (`ACF > 0.7` at lag 20) |

Dojo datasets expose equivalent profiles via `GET /v1/dojo/datasets/{dataset_id}/series/{series_id}/profile` (up to 200,000 points, adding 48-bucket `shape` and `labelled_shift`) and `GET /v1/dojo/datasets/{dataset_id}/profile` (up to 1,000,000 points shared across series, adding cross-series `pairs` correlated `>= 0.5` with lead/lag offsets).

### Catalogue, recording and live views

The catalogue document contains `brokers` (`protocol`: `mqtt`, `http` or `push`), `devices`, `readings` and `groups`. On `push` connections, a reading's `topic` names its metric key (`metric` or `service/metric` on `POST /v1/ingest`, and `service/instance/metric{key=value,...}` on `POST /v1/ingest/otlp`).

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| `GET` | `/catalogue` | Current catalogue document, revision, effective `runtime.bindings` and `can_edit` | Member |
| `PUT` | `/catalogue` | Save structural edits at `expected_revision` | `manage_sources` |
| `GET` | `/catalogue/revisions` | Historical catalogue revisions | Member |
| `POST` | `/brokers/check` | On-demand connectivity probe (`MQTT CONNECT` without subscribing, or one HTTP `GET`) | `manage_sources` |
| `POST` | `/brokers/{broker_id}/reconnect` | Force an immediate collector reconnect, resetting retry backoff | `manage_sources` |
| `GET` | `/source-credentials` | List envelope-encrypted source credential metadata (never secrets) | `manage_sources` |
| `PUT` | `/source-credentials/{credential_id}` | Create or replace an AES-256-GCM envelope-encrypted MQTT or HTTP credential | `manage_sources` |
| `DELETE` | `/source-credentials/{credential_id}` | Delete an unreferenced source credential (`204`) | `manage_sources` |
| `POST` | `/source-credentials/rotate-kek` | Re-wrap stored credential DEKs from `CREDENTIAL_ENCRYPTION_KEY_PREVIOUS` onto `CREDENTIAL_ENCRYPTION_KEY` | `manage_sources` |
| `POST` | `/sources/discover` | Bounded live payload inspection for an MQTT or HTTP source, inferring candidate devices, topics/paths and RFC 6901 JSON Pointers | `manage_sources` |
| `GET` | `/sources/{connection_id}/tokens` | List scoped push ingest tokens (metadata and 4-char hint only) | `manage_sources` |
| `POST` | `/sources/{connection_id}/tokens` | Mint a source-scoped push ingest token (`offkey_ingest_*`; raw secret returned once) | `manage_sources` |
| `DELETE` | `/sources/{connection_id}/tokens/{token_id}` | Revoke a push ingest token immediately (`204`) | `manage_sources` |
| `POST` | `/ingest` | Ingest a JSON or NDJSON sample batch for the token's `push` source; returns `200` after TimescaleDB commit, supports 24h `Idempotency-Key`, returns `503` + `Retry-After` under backpressure and `409` when recording is off | Scoped ingest token |
| `POST` | `/ingest/otlp` | Ingest an OTLP/HTTP JSON `ExportMetricsServiceRequest` (`gauge` / `sum`) through the same durable commit and backpressure path | Scoped ingest token |
| `PUT` | `/recording` | Apply recording policy changes for `reading_ids` or hierarchical `rule_changes` | `manage_sources` |
| `POST` | `/recording/preview` | Preview affected readings and active monitors that would stop | `manage_sources` |
| `POST` | `/recording/status` | Active recording state and latest values for `reading_ids` | Member |
| `GET` | `/recording/health` | Ordered server-side collection `diagnosis` plus raw collector diagnostics | Member |
| `GET` | `/storage` | TimescaleDB size, storage cap and retention policy status | Member |
| `GET` | `/live/measurements` | Poll active in-memory live preview samples after `after_sequence` (optionally scoped to `view_id`) | Member |
| `POST` | `/live/views` | Open a bounded 45-second in-memory live preview lease for `reading_ids` | `manage_sources` |
| `POST` | `/live/views/{view_id}/renew` | Renew an open live preview lease (optionally updating `reading_ids`) | `manage_sources` |
| `DELETE` | `/live/views/{view_id}` | Close a live preview immediately (`204`) | `manage_sources` |

### Monitors and evidence

Monitors are addressed everywhere by `monitor_id`; internal workload leases and process details remain private to the server.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/monitors` | List monitors with lifecycle stage, shadow flag, origin rationale and watched `reading_ids` | Optional `active` |
| `GET` | `/monitors/overview` | Workspace summary of monitors and selected monitor runtime status | Optional `selected_monitor_id` |
| `GET` | `/monitors/{monitor_id}` | Detailed monitor configuration (including pinned `component_graph` and `origin` history) | Path: `monitor_id` |
| `POST` | `/monitors/component-graph` | Start a live or shadow monitor executing a pinned `aberration.graph/1` component graph (`201 Created`) | Body: `display_name`, `graph`, `bindings`, optional `max_stale_ms`, `shadow`, `fuel`, `rationale` |
| `PATCH` | `/monitors/{monitor_id}` | Rename a monitor | Body: `display_name` |
| `POST` | `/monitors/{monitor_id}/stop` | Stop a monitor and release its workload (`moves` to `/monitors/ended` with historical evidence intact) | Path: `monitor_id`, optional `note` (required for agent keys) |
| `DELETE` | `/monitors/{monitor_id}` | Remove a monitor (`204`); moves to `/monitors/ended` unless `erase=true` purges results immediately | Optional `erase` |
| `GET` | `/monitors/ended` | List stopped/removed monitors, newest ended first | `limit` (max `200`) |
| `GET` | `/monitors/{monitor_id}/data` | Preview counts of `alarms`, `results` and `runs` that erasing an ended monitor will delete (`409` if still running) | Path: `monitor_id` |
| `DELETE` | `/monitors/{monitor_id}/data` | Permanently erase an ended monitor's evidence, alarms and history | Path: `monitor_id` |
| `GET` | `/evidence` | Inference evidence rows covering one `reading_id` | `reading_id`, `limit` |
| `GET` | `/evidence/chart` | Cursor-paginated chart evidence (including port inputs, `forecasts`, `detector_results` attributions and `muted` shadow firings) | `device_id` or repeated `reading_id` (up to `200`), optional `monitor_id`, `alarm`, 4-part cursor, `limit` |

Starting a monitor via `POST /v1/monitors/component-graph`:

- `bindings` maps each graph input `id` to one or more recorded numeric catalogue `reading_id`s matching the input's lane count.
- **Live starts (`shadow: false`):** require `manage_monitors` (or an agent key with `starts: "live"`), claim all bound readings exclusively (`409` if another active live monitor already watches any of them), and require every custom component in `graph.nodes` to hold an approved `live` review (or match a shipped built-in digest).
- **Shadow starts (`shadow: true`):** share readings without exclusive claims, accept `tested`, `reviewed` and built-in components, write muted `monitoring_evidence` rows (`alarm: false, muted: true`, queryable via `GET /v1/evidence/chart?alarm=true`), and suppress `anomalies` rows, silence alarms and alert emails.
- Chart evidence forward cursors require all four fields together whenever paginating: `after_created`, `after_timestamp`, `after_monitor_id` and `after_sequence_number`.

### Favourites and alarms

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/favorites` | List the current member's pinned items (`device`, `reading`, `monitor`), oldest first | Optional query: `kind` |
| `POST` | `/favorites` | Pin a device, reading or monitor (up to 256 per member; idempotent) | Body: `kind`, `id` |
| `DELETE` | `/favorites` | Unpin an item (`204`) | Query: `kind`, `id` |
| `GET` | `/alarms/count` | Count alarms | Optional query: `since` |
| `POST` | `/alarms/query` | Query Reporting alarms with catalogue labels, summary and per-reading counts (read-only; open to all members and agent keys) | Body: `reading_ids`, optional `reading_id`, `monitor_id`, `since`, `until`, `max_p_value`, `limit`, `before` |
| `GET` | `/alarms/{alarm_id}` | Single anomaly with full retained `monitoring_evidence` (including sensor `attributions`) | Path: `alarm_id` |
| `POST` | `/alarms/deletion-preview` | Freeze an exact matching deletion selection for 10 minutes (`manage_alarms`) | Body: `alarm_ids` or `query`, optional `exclude_ids` |
| `POST` | `/alarms/delete` | Atomically delete a previewed selection (`manage_alarms`; idempotent on retry) | Body: preview `token` |
| `GET` | `/alarms` | Newest alarms for a device, reading list or fleet | Query: `device_id` or repeated `reading_id` (up to `200`), optional `monitor_id`, `limit` |
| `POST` | `/alarms` | Record a manual alarm and queue alert email (`201`, `manage_alarms`) | Body: `reading_ids`, `timestamp`, `alarm_type`, `value`, optional `value_type` |
| `DELETE` | `/alarms/{alarm_id}` | Delete a single alarm (`204`, `manage_alarms`) | Path: `alarm_id` |

### Dojo datasets

Frozen offline datasets for benchmarking detection graphs independently of live retention. Every route under `/dojo` requires `use_dojo` for members (reads included) and is open to agent keys subject to holdout label rules.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/dojo/datasets` | List datasets, newest first, with member or agent creator metadata | `limit`, `offset`, optional `mine` |
| `POST` | `/dojo/datasets/csv` | Upload a wide or long CSV (`text/csv`, up to 100 MB, 64 series, 5,000,000 points) | Query: `name`, `layout` (`wide` or `long`), optional `timestamp_column`, `series_column`, `value_column`, `delimiter`, `filename`, `description`, `label_column` (`0`/`1` wide column), `hide_labels` (members only), `request_id` |
| `POST` | `/dojo/datasets/history` | Snapshot recorded catalogue readings over a time window into a frozen dataset | Body: `name`, `reading_ids`, `end`, optional `start`, `hide_labels` (members only), `request_id` |
| `POST` | `/dojo/datasets/{dataset_id}/faults` | Copy a dataset with up to 20 synthetic faults (`step`, `drift`, `gain`, `noise`, `spike`, `freeze`, `gap`, `out_of_range`), adding each fault as a non-overlapping label (`201`) | Body: `name`, optional `description`, `faults`, optional `end_at` |
| `GET` | `/dojo/datasets/{dataset_id}` | Dataset metadata, series list and `labels_hidden` flag | Path: `dataset_id` |
| `GET` | `/dojo/datasets/{dataset_id}/csv` | Stream dataset as wide CSV (`timestamp` + series columns, plus `0`/`1` label column when `include_labels=true`) | Path: `dataset_id`, optional `include_labels` (`403` to agent keys when `labels_hidden`) |
| `PATCH` | `/dojo/datasets/{dataset_id}` | Rename, update description, or toggle `labels_hidden` (members only for holdout toggle) | Body: `name`, `description`, `labels_hidden` |
| `DELETE` | `/dojo/datasets/{dataset_id}` | Delete a dataset and its points (`204`; agent keys may delete only datasets they created) | Path: `dataset_id` |
| `GET` | `/dojo/datasets/{dataset_id}/series/{series_id}/points` | Paginated chronological points of one series | `after`, `limit` (max `10,000`) |
| `GET` | `/dojo/datasets/{dataset_id}/profile` | Multi-series dataset summary, correlated pairs and label summary | Path: `dataset_id` |
| `GET` | `/dojo/datasets/{dataset_id}/series/{series_id}/profile` | Single-series statistical and ACF/PACF profile | Path: `dataset_id`, `series_id` |
| `GET` | `/dojo/datasets/{dataset_id}/labels` | Confirmed anomaly labels ordered by `start_at` (empty list for agent keys when `labels_hidden`) | Path: `dataset_id` |
| `GET` | `/dojo/datasets/{dataset_id}/label-suggestions` | Candidate label episodes derived from live monitor alarms during a history copy's window | Optional `gap_seconds` (default `600`) |
| `POST` | `/dojo/datasets/{dataset_id}/labels` | Add one confirmed non-overlapping anomaly label (members only) | Body: `start_at`, `end_at`, optional `note` |
| `POST` | `/dojo/datasets/{dataset_id}/labels/batch` | Atomically add up to 200 non-overlapping labels (`201`, dataset max 500; members only) | Body: `labels` |
| `GET` | `/dojo/datasets/{dataset_id}/pending-labels` | Pending label proposals awaiting member review | Path: `dataset_id` |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels` | Propose up to 200 candidate label intervals (open to agent keys unless `labels_hidden`) | Body: `labels`, optional `rule`, `replace` |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels/by-rule` | Propose intervals where a boolean expression over series holds (up to 200; open to agent keys unless `labels_hidden`) | Body: `condition`, optional `min_duration_seconds`, `merge_gap_seconds`, `note`, `replace` |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels/accept` | Promote selected pending proposals into confirmed labels (`201`, members only) | Body: `items` |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels/dismiss` | Dismiss pending label proposals (`204`, members only) | Body: `ids` |
| `PATCH` | `/dojo/datasets/{dataset_id}/labels/{label_id}` | Adjust a label's interval or note (members only) | Body: `start_at`, `end_at`, `note` |
| `DELETE` | `/dojo/datasets/{dataset_id}/labels/{label_id}` | Delete a confirmed label (`204`, members only) | Path: `dataset_id`, `label_id` |
| `POST` | `/dojo/deletions` | Bulk-delete up to 100 datasets (and legacy IDs) in one request, returning `deleted` and `refused` | Body: `dataset_ids`, optional `experiment_ids` |

To evaluate a detection graph against a Dojo dataset (including precision, recall, detection delay and multivariate attributions against confirmed labels), call `POST /v1/components/replay-graph` with `dataset_id`.

### Chats

Interactive design conversations between a member (`manage_monitors`) and either the server-hosted assistant (`ANTHROPIC_API_KEY`) or an external agent key over MCP.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/conversations/assistant` | Availability, configured model and disabled reason for the hosted assistant | — |
| `GET` | `/conversations/agents` | Organization agent keys available to answer conversations | — |
| `GET` | `/conversations` | Caller's conversations (member's own, or conversations assigned to an agent key), newest first | — |
| `POST` | `/conversations` | Start a conversation (immediately triggers hosted assistant reply when `responder: "assistant"` and `message` is supplied) | Body: optional `title`, `responder` (`assistant` or `agent`), `agent_id`, optional `message` |
| `GET` | `/conversations/{conversation_id}` | Conversation metadata and ordered messages (open to assigned agent key) | Optional query: `after` |
| `POST` | `/conversations/{conversation_id}/messages` | Append a message as the member or assigned agent key (`409` while hosted assistant is `working`) | Body: `parts` (`1–12` items: `text`, `readings`, `references`, `component`, `replay`, `graph`, `choices`, `steps`) |
| `PATCH` | `/conversations/{conversation_id}` | Rename conversation or switch responder (`assistant` ↔ `agent`) | Body: optional `title`, `responder`, `agent_id` |
| `DELETE` | `/conversations/{conversation_id}` | Delete conversation and messages (components, saved graphs and monitors created during it remain) | — |

Conversation `state` transitions through `waiting` (awaiting external agent reply), `working` (hosted assistant executing tool turns, timed out after `ASSISTANT_RUN_MINUTES`), `idle` (agent replied) and `failed` (with plain-text `problem`).

### Component library and saved graphs

Members (`manage_monitors`) and agent keys author single-file Rust WebAssembly components (`components/wit/component.wit`), compile and replay them inside `core`'s `unshare` + `chroot` sandbox (requiring `COMPONENTS_DIR`, `COMPONENT_BUILD_DIR` and `COMPONENT_HOST`), manage saved `aberration.graph/1` pipelines, and govern promotion to `shadow` and `live` monitors.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/components` | List library component versions (members see all; keys see their own drafts plus all versions past draft) | Optional query: `name`, `stage` |
| `GET` | `/components/template` | Starter `src/lib.rs`, WIT contract and sandbox host rules | — |
| `GET` | `/components/host-models` | Host-backed built-in components (`timestral-forecaster@0.1.0`, `window-scorer@0.1.0`) with digests and live inference readiness | — |
| `POST` | `/components/host-models/download` | Trigger background weight download for a checkpoint on the forecast service (`202 Accepted`) | Body: `model` |
| `POST` | `/components/replay-graph` | Replay a pinned `aberration.graph/1` graph over recorded telemetry or a Dojo `dataset_id`, returning firings, sensor `attributions` and `label_evaluation` | Body: `graph`, `bindings` (or `readings_csv`), optional `dataset_id`, `days` (`1–14`), `max_stale_ms`, `include_recording` |
| `GET` | `/components/graphs` | List saved workspace component graphs, newest updated first | — |
| `POST` | `/components/graphs` | Save a component graph (`aberration.graph/1`) and optional canvas `layout` | Body: `name`, optional `description`, `graph`, optional `layout` |
| `GET` | `/components/graphs/{graph_id}` | Read one saved component graph and layout | — |
| `PUT` | `/components/graphs/{graph_id}` | Update a saved component graph, metadata or layout | Body: optional `name`, `description`, `graph`, `layout` |
| `DELETE` | `/components/graphs/{graph_id}` | Delete a saved component graph (members only) | — |
| `POST` | `/components` | Create an immutable component draft (`id = sha256(name, source)`; existing `name` requires latest version as `parent_id`) | Body: `name`, `source`, optional `parent_id`, `conversation_id` |
| `GET` | `/components/{component_id}` | Component card, Rust source, parent diff, version lineage, replays and promotions | — |
| `POST` | `/components/{component_id}/build` | Compile draft in offline namespace sandbox (`200` with `build_log` on compile errors) | — |
| `POST` | `/components/{component_id}/replays` | Build if needed and replay over recorded readings; passing every tick promotes a `draft` to `tested` | Body: `reading_id` or `bindings`, `days` (`1–14`), `settings` |
| `GET` | `/components/{component_id}/replays/{replay_id}` | Replay summary, firing timestamps, bucketed port envelopes and per-tick fuel usage | — |
| `POST` | `/components/{component_id}/reviews` | Submit a `tested` version for promotion review (`shadow` or `live`) | Body: `target` (`shadow` or `live`), optional `note` |
| `POST` | `/components/{component_id}/reviews/{promotion_id}` | Approve or decline a `waiting` promotion review (members only; four-eyes enforced) | Body: `decision` (`approve` or `decline`), optional `note` |
| `GET` | `/component-policy` | Read component promotion policy rules and default level (`ask`) | — |
| `PUT` | `/component-policy` | Replace promotion policy rules (`manage_members`, members only) | Body: `rules` (`target`, optional `role` and `agent_id`, `level`: `ask`, `reviewer` or `automatic`) |

Promotion rules resolve by specificity (`+2` matching authoring `agent_id`, `+1` matching card `role`; fallback `ask`). When `level` is `reviewer` and `ANTHROPIC_API_KEY` is configured, `AnthropicComponentReviewer` audits the source and diff within size bounds, deferring to human `waiting` review if unconfigured or inconclusive.

### MCP server for agents

The gateway serves a stateless [Model Context Protocol](https://modelcontextprotocol.io) endpoint over streamable HTTP at `POST /v1/mcp` (`https://<dashboard>/api/v1/mcp`). Authenticate every request with `Authorization: Bearer offkey_…` (missing keys return `401`; member JWTs return `403`; `GET` returns `405`).

| Tool(s) | Purpose | Underlying route(s) |
| --- | --- | --- |
| `get_access`, `get_system_health` | Check key permissions, free monitor capacity, unhealthy monitors, silent devices, waiting component reviews and recent alarms | `GET /agents/me`, `GET /monitors`, `GET /devices`, `POST /alarms/query`, `GET /components`, `GET /components/graphs` |
| `list_devices`, `list_readings` | Discover devices, recorded readings, current values and existing monitor holders | `GET /devices`, `GET /devices/{device_id}/readings`, `GET /monitors`, `GET /readings/{id}/measurements` |
| `profile_reading`, `get_values` | Inspect cadence, gaps, seasonality and autocorrelation, or fetch raw points over a window | `GET /readings/{reading_id}/profile`, `GET /readings/{reading_id}/measurements/buckets` |
| `read_library`, `download_host_model` | Browse compiled library components or host-backed models (`host_models=true`), inspect source/replays/promotions, and prefetch checkpoint weights | `GET /components`, `GET /components/{component_id}`, `GET /components/host-models`, `POST /components/host-models/download` |
| `get_component_template`, `write_component`, `replay_component`, `request_component_review` | Fetch the WIT/Rust template, compile a new component version in the sandbox, replay it to reach `tested`, and request `shadow` or `live` review | `GET /components/template`, `POST /components`, `POST /components/{id}/build`, `POST /components/{id}/replays`, `POST /components/{id}/reviews` |
| `replay_graph` | Replay a pinned `aberration.graph/1` pipeline over recorded telemetry or a Dojo dataset—optionally injecting synthetic `faults` first—and return firings, precision/recall/delay and sensor `attributions` | `POST /dojo/datasets/history`, `POST /dojo/datasets/{id}/faults`, `POST /components/replay-graph` |
| `list_saved_graphs`, `get_saved_graph`, `save_graph` | List, read, create or update shared `aberration.graph/1` designs in the workspace | `GET /components/graphs`, `POST /components/graphs`, `GET /components/graphs/{graph_id}`, `PUT /components/graphs/{graph_id}` |
| `get_dataset`, `get_dataset_values`, `profile_series`, `propose_labels`, `delete_mine` | Inspect Dojo datasets, read series points and profiles, propose rule- or interval-based labels, and clean up agent-created datasets | `GET` / `DELETE /dojo/datasets*`, `POST /dojo/datasets/{id}/pending-labels*` |
| `list_monitors`, `get_monitor`, `get_monitor_alarms`, `find_alarms` | Inspect live and shadow monitors, their pinned graphs, alarms (including muted shadow episodes and multivariate sensor `attributions`) and fleet-wide Reporting queries | `GET /monitors`, `GET /monitors/{monitor_id}`, `GET /evidence/chart`, `POST /alarms/query` |
| `list_conversations`, `read_conversation`, `reply_to_conversation` | Poll assigned chats, read messages (including `@`-mention `references`) and post structured replies with text, references, component/replay/graph cards or choices | `GET /conversations`, `GET /conversations/{conversation_id}`, `POST /conversations/{conversation_id}/messages` |
| `start_component_graph_monitor`, `stop_monitor` | Start a shadow or live component-graph monitor, or stop a shadow monitor started by the same key (visible only when `starts` is `shadow` or `live`) | `POST /monitors/component-graph`, `POST /monitors/{monitor_id}/stop` |

Every tool invokes the gateway's routes in-process with the caller's agent key, inheriting identical permissions, holdout-dataset protections, rate limits and validation errors (returned with MCP `isError: true`). Unknown tool arguments are rejected rather than ignored.

### Typed SDK clients

`backend/libs/sdk` provides generated Python (`aberration-sdk`) and zero-dependency TypeScript (`typescript/aberration.ts`) clients exposing every `/v1` operation (except raw `/v1/ingest` pushes), kept in sync by `backend/scripts/generate_pipeline_types.py --check`. Usage examples are in [Agents](../user-guide/agents.md#script-it-with-the-sdk).

### Gateway health

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Process liveness probe (mounted outside the `/v1` prefix) |

## Core worker probes

When `aberration-core` runs worker-only roles (such as `--role control,ingest`), it serves only operational probes and mounts no `/v1/*` routes. Under `--role all`, the same `/ready` and `/ready/schema` endpoints sit alongside `/health` and `/v1/*`.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Process liveness |
| `GET` | `/ready` | Full startup and runtime readiness (schema, database, control loops and collector writer) |
| `GET` | `/ready/schema` | Database schema initialization or verification readiness |

## Error model

| Status | Meaning |
| --- | --- |
| `200` / `201` / `202` / `204` | Successful read, creation, accepted background download or deletion |
| `400` | Malformed request syntax or unsupported state transition |
| `401` / `403` | Missing/invalid credentials or insufficient role/key permissions |
| `404` | Target resource not found |
| `409` | Revision conflict, duplicate claim, active-account guard or idempotency payload mismatch |
| `413` | Upload or push ingest batch exceeds byte/item ceiling |
| `422` | Schema, graph wiring or semantic input validation failure |
| `429` | Rate-limit budget exceeded |
| `500` / `503` | Internal failure, unconfigured sandbox/forecast dependency, push backpressure (`Retry-After`) or active release maintenance |

Error responses return a JSON object with `detail` (a plain-language message or per-field validation list).

## Related pages

- [Architecture](../development/architecture.md)
- [Data model](data-model.md)
- [Agents](../user-guide/agents.md)
- [Testing and debugging](../development/testing-debugging.md)
