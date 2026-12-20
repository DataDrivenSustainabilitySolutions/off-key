# Backend API

The HTTP API under `/v1`, its MCP server, authentication and error model.

## Base URLs

| Service | Local base URL | Interactive schema |
| --- | --- | --- |
| Core API | `http://localhost:8000/v1` | `http://localhost:8000/docs` |

Deployed installations serve the gateway under `/api` on the dashboard host and
start it with `--root-path /api`. Its schema at `/api/openapi.json` therefore
names `/api` under `servers`, and the interactive schema opens at `/api/docs`.

The gateway's OpenAPI document is written for clients that read it instead of
this page, AI agents included. Every operation is named after its handler, has
a description, and protected operations declare the `bearerAuth` scheme rather
than an `Authorization` parameter. The document's introduction maps the web
app's words (sources, readings, monitors, alarms) to the API's. Contract tests
in `backend/tests/contracts/test_gateway_openapi.py` keep it that way.

## Authentication expectations

| Endpoint group | Client behaviour | Current enforcement note |
| --- | --- | --- |
| Authentication | Public calls without a bearer token | Public by design |
| Demo status | Public call without a bearer token | Reports whether this installation allows public reads; contains no credentials |
| Devices and measurements | Send the login bearer token | Active, verified membership required |
| Monitors and alarms | Send the login bearer token | Members read; writes need `manage_monitors` or `manage_alarms` |
| Favourites | Send the login bearer token | Server selects the current member as owner |
| Members and roles | Send the login bearer token | Profile and roles for every member; `manage_members` changes them |
| Agents | Send the agent's key as the bearer token | A key reaches only operations marked `x-agent-access`; `manage_members` creates and revokes keys |
| Health and readiness | No token | Public operational probes in local deployments |

!!! important
    Always send `Authorization: Bearer <token>` for non-authentication user workflows.

An explicitly enabled [public demo](../operations/public-demo.md) also accepts
anonymous requests on its read allowlist. Every unlisted anonymous request is
refused. Administrator tokens continue to use normal membership and permissions.

## Gateway API — `/v1`

### Public demo status

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| `GET` | `/demo` | Public-access capability and source attribution; `enabled: false` on ordinary installations | Public |

### Authentication

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `POST` | `/auth/accept-invitation` | Activate an invited account | Body: `token`, `password` |
| `POST` | `/auth/login` | Authenticate, mint a JWT and set the session cookie; `expires_in` and `session_expires_in` count seconds | Body: `email`, `password`, optional `remember_me` (keep the cookie across browser restarts for 30 days instead of 12 hours) |
| `POST` | `/auth/password-reset` | Send reset mail when the account exists; the answer is the same either way | Body: `email` |
| `POST` | `/auth/password-reset/confirm` | Set a new password with the token from the reset mail | Body: `token`, `new_password` |
| `POST` | `/auth/refresh` | Mint a new JWT from the session cookie, rotating it daily without extending the sign-in; 401 clears the cookie | Session cookie |
| `POST` | `/auth/logout` | Revoke the supplied bearer token and remembered session, then clear its cookie | Current bearer token and session cookie, when present |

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
| `GET` | `/me` | Current profile | Active member |
| `GET` | `/members` | List organization members | `manage_members` |
| `POST` | `/invitations` | Invite or resend; body `email`, `role` | `manage_members` |
| `PATCH` | `/members/{member_id}` | Change `role`, `is_active` or both; fields left out keep their value | `manage_members` |
| `DELETE` | `/members/{member_id}` | Permanently remove a disabled member and personal favorites/sessions; 204 on success, 409 if active, 404 if missing | `manage_members` |
| `GET` | `/permissions` | Every permission a role can grant, with a description | Active member |
| `GET` | `/roles` | Roles with their permissions and how many members hold each | Active member |
| `POST` | `/roles` | Create a role; body `name`, `permissions`; the id is derived from the name | `manage_members` |
| `PATCH` | `/roles/{role_id}` | Rename a role or replace its permissions | `manage_members` |
| `DELETE` | `/roles/{role_id}` | Delete a role no member holds; 204 | `manage_members` |
| `GET` | `/agents` | Agents that hold a key, each with the end of its key and what it may start | `manage_members` |
| `POST` | `/agents` | Create an agent and its key; body `name` and `starts` (`nothing`, `shadow` or `live`; `nothing` when left out). The answer carries `key` this once | `manage_members` |
| `PATCH` | `/agents/{agent_id}` | Set what the key may start; body `starts` | `manage_members` |
| `DELETE` | `/agents/{agent_id}` | Revoke the key, which stops working at once; 204. Services the agent started keep running | `manage_members` |
| `GET` | `/agents/me` | The agent a key belongs to and what it may start | A key |

Every active member can read everything outside the Dojo. A role grants the
permissions:
`manage_sources` (catalogue, collection and live preview), `manage_monitors`
(monitors and pipelines), `manage_alarms` (creating and deleting alarms),
`use_dojo` (the Dojo, reads included) and `manage_members` (members and roles). `GET /me` returns the member's
`role` and the `permissions` it grants. Two roles are built in: `admin`
(Administrator) always holds every permission and cannot be changed, and `user`
(Member) is what an invitation gives unless it names another role. Neither can be
deleted. A change that would leave no active member able to manage members is
refused with 409. Account and token lifecycle details are in
[Single-organization operation](../single-organization.md).

#### Keys for agents

An agent sends its key as `Authorization: Bearer <key>` in place of a member's
token. A key starts with `offkey_`, is shown once when it is created and is
stored only as a digest. It has no role and no permissions. What it may call is
decided per operation, and the gateway's OpenAPI document marks each such
operation with `x-agent-access`:

- `any`: every key. These are the reads an agent designs with (devices,
  readings and their measurements and profile, pipeline components, designs,
  monitors and their pipelines, evidence and alarms), validating and editing a
  design that is not saved, testing a design on history in the Dojo (copying
  history into a dataset, starting a run and reading its results), and
  proposing a design to a member, reading proposals and withdrawing its own.
  A key also cleans up after itself: it cancels and deletes the Dojo runs it
  queued and the datasets it made, and deletes its own proposals once
  withdrawn or declined. The services check that the key made each one, and
  keep a run that a monitor or an open or accepted proposal names as its test.
- `start`: only a key whose `starts` is `shadow` or `live`. These are
  `POST /pipelines/apply`, which starts a monitoring service, and cancelling an
  activation. A key with `shadow` starts shadow runs only: a start without
  `shadow` set answers 403. A key cannot replace a running service:
  `replace_monitor_id` answers 403.

Every other operation answers a key with 403, among them stopping, renaming
and deleting monitors and alarms, deciding on a proposal, changing the library,
labels and others' datasets and runs in the Dojo, sources, members, roles and the keys themselves. A new operation is closed to
keys until it is marked.

An agent that speaks the Model Context Protocol does not have to call these
operations itself: it finds them as tools at `/v1/mcp`, see
[MCP server for agents](#mcp-server-for-agents).

### Devices and measurements

Devices and readings are named by their catalogue ids, `devices[].id` and
`readings[].id` of `GET /v1/catalogue`. The installation resolves where their
values are stored.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/devices` | Catalogue devices with their `reading_ids`, `online` and `last_seen` | Query: optional `active` |
| `GET` | `/devices/{device_id}/readings` | The catalogue readings of one device | Path: `device_id` |
| `GET` | `/readings/{reading_id}/measurements` | Recorded values of one reading (`float`, `bool`, or `str` with `timestamp` event time and `received_at` receipt time) | Query: `limit`, cursor fields, `paginated` |
| `GET` | `/readings/{reading_id}/measurements/buckets` | Recorded history as original samples, averages with ranges, or legacy extrema (boolean readings return raw `0.0`/`1.0` state points) | Query: `start` (omit for all stored history), `end` (default now), `buckets` (10–2000, default 600), optional `view` (`auto` or `raw`), `window_ms` |
| `GET` | `/readings/{reading_id}/profile` | What the reading looks like: interval, range, gaps, daily and weekly rhythm, flat spells | Query: `days` (1–90, default 14) |

With `view=auto`, dense ranges return epoch-aligned bucket means calculated from
the original measurements, plus `minimum`, `maximum`, `count`, `start` and `end`.
Sparse ranges return original samples. `window_ms` optionally sets a minimum
averaging interval (1–86,400,000 ms); wider ranges may require a larger interval.
`view=raw` always returns original samples across the whole range. Where the
range holds more than four per pixel column (three columns per bucket), it keeps
each epoch-aligned column's first, last, lowest and highest sample and reports
the column width as `column_ms`; a line through them covers the same pixels as
every sample would, and no spike is lost. `column_ms` is 0 when every sample is
returned. Both views use an envelope with `representation` (`raw` or `mean`),
`points`, `interval_ms`, `sample_count`, `extent` and `column_ms`. Counts and
extent describe the whole requested range. Empty
buckets are omitted. Without `view`, the response remains the legacy list of
bucket extrema.

A profile says what a reading looks like, so a design can be fitted to it
without reading its history:

```http
GET /v1/readings/stream:dc-current/profile?days=14
```

| Field | Meaning |
| --- | --- |
| `first`, `last` | The earliest and latest value in the window |
| `coverage` | Share of the time between them that holds values, from 0 to 1, counted in buckets of `bucket_seconds` |
| `longest_outage_seconds` | The longest stretch without a value |
| `minimum`, `maximum` | How far the values reach |
| `daily_rhythm` | Share of the variation that the hour of the day explains, from 0 to 1; near 0 for a reading without a daily pattern. Null below two days |
| `weekly_rhythm` | Share that the day of the week and the hour together explain. Well above `daily_rhythm`, weekdays differ. Null below fourteen days |
| `level_change` | How far the level moved from the first day to the last, in spreads of the reading |
| `recent.interval_seconds`, `recent.interval_p90_seconds` | The usual time between two values, and the time nine in ten arrive within. Far apart, the reading reports on change |
| `recent.gaps`, `recent.longest_gap_seconds` | Pauses longer than five usual intervals |
| `recent.mean`, `recent.spread`, `recent.median`, `recent.p05`, `recent.p95` | Where the values lie |
| `recent.typical_change` | The usual change from one value to the next; against `spread` it says how noisy the reading is |
| `recent.flat_share`, `recent.longest_flat_seconds` | How often and how long the reading stays the same |
| `recent.distinct`, `recent.levels` | How many different values there are, and the values where there are at most ten |

The window fields come from the lowest and highest value of each bucket, so
they hold for windows of any length. `recent` looks at the newest values one by
one, up to 5000 of them. A window without values answers with nulls.

`autocorrelation` says how the reading relates to its own past, as context for
lags, a season or a subsequence length. Its first entry reads the newest
values, its second the window's buckets, so it spans daily and weekly cycles.
Each puts the values on an even grid of `step_seconds` (the last value at or
before each step; `regular` says the values arrived evenly) and gives `acf`
and `pacf` from lag 1, a `bound` beyond which a value differs from noise,
`suggested_lags` by partial autocorrelation, `seasons` from the peaks of the
autocorrelation, and `persistent` where it stays above 0.7 twenty lags back: a
level that wanders, which a Change step or a forecaster takes out before lags
or a detector. A Dojo series has the same profile:

```http
GET /v1/dojo/datasets/{dataset_id}/series/{series_id}/profile
```

It reads the first 200,000 values: its first entry the first 4096 of them,
where a design learns, its second all of them on a coarser grid. Beside the
autocorrelation it gives `values` (how the values arrive and move, as a
reading's `recent`), `shape` (mean, lowest and highest value in 48 equal
stretches), `level_change` (the last tenth's mean minus the first tenth's, in
spreads) and `labelled_shift` (the mean inside the dataset's labels minus the
mean outside, in spreads). A whole dataset has a profile too:

```http
GET /v1/dojo/datasets/{dataset_id}/profile
```

It gives each series the same figures with its `cycles` and best `lags`
instead of the full autocorrelation, `pairs` of series whose values or changes
correlate by 0.5 or more on a shared grid of at most 512 steps, with the lead
of up to five steps where the changes correlate most, and the `labels`' count,
share of the span and usual length. It reads 1,000,000 values, shared among
the series.

Measurement cursors:

- Use `after_timestamp` for historical event-time pagination.
- Use `after_created` and `after_event_timestamp` together for live ingestion-order pagination.
- Do not mix historical and live cursor forms.

```http
GET /v1/readings/stream:cpu-usage/measurements?limit=200
Authorization: Bearer <token>
```

### Catalogue, recording and live views

The catalogue `document` holds `brokers`, `devices`, `readings` and `groups`;
devices and readings name their broker as `broker_id`. A broker's `protocol` is
`mqtt`, `http` or `push`. On an HTTP broker a reading's `topic` is its request
path; both MQTT and HTTP readings may carry a `timestamp_pointer` (RFC 6901
JSON pointer to an ISO-8601 or Unix epoch event timestamp) and the field is
absent from readings that have none. On a `push` source a reading's `topic` is
its metric name for `POST /v1/ingest`, `service_name/metric` when a sample
names its service. An OTLP point matches the topic
`service/instance/metric{key=value,...}`, leaving out absent parts and the
braces when the point has no attributes; a backslash escapes `\`, `/` and `{`
in the parts and `\`, `,`, `=`, `{` and `}` in attribute keys and values. Changes need
`manage_sources`, which TACTIC checks.

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| `GET` | `/catalogue` | Saved document, revision, how each reading is recorded (`runtime.bindings`) and `can_edit` | Member |
| `PUT` | `/catalogue` | Save structural changes at `expected_revision` | `manage_sources` |
| `GET` | `/catalogue/revisions` | Saved catalogue revisions | Member |
| `POST` | `/brokers/check` | One MQTT CONNECT to a saved broker (`broker_id`), then disconnect; never subscribes. For an HTTP broker, one `GET` for the path of its first reading | `manage_sources` |
| `POST` | `/brokers/{broker_id}/reconnect` | Restart recording from a broker now, resetting its retry backoff | `manage_sources` |
| `GET` | `/source-credentials` | List envelope-encrypted DB source credentials (metadata only; never secrets) | `manage_sources` |
| `PUT` | `/source-credentials/{credential_id}` | Create or replace an envelope-encrypted MQTT or HTTP source credential | `manage_sources` |
| `DELETE` | `/source-credentials/{credential_id}` | Delete a stored source credential when no saved source still references it; 204 | `manage_sources` |
| `POST` | `/source-credentials/rotate-kek` | Re-wrap stored credential DEKs from `CREDENTIAL_ENCRYPTION_KEY_PREVIOUS` onto `CREDENTIAL_ENCRYPTION_KEY` | `manage_sources` |
| `POST` | `/sources/discover` | Bounded live auto-discovery for an MQTT or HTTP source, inferring candidate devices, topics/paths and RFC 6901 JSON pointers | `manage_sources` |
| `GET` | `/sources/{connection_id}/tokens` | List scoped push ingest tokens for a `push` source (metadata and hint only) | `manage_sources` |
| `POST` | `/sources/{connection_id}/tokens` | Create a scoped push ingest token (`offkey_ingest_*`); secret is returned once | `manage_sources` |
| `DELETE` | `/sources/{connection_id}/tokens/{token_id}` | Revoke a push source ingest token immediately; 204 | `manage_sources` |
| `POST` | `/ingest` | Ingest a batched JSON or NDJSON reading payload for the token's `push` source; acks only after durable TimescaleDB commit; supports `Idempotency-Key` and fails fast with `503` + `Retry-After` under backpressure and answers `409` while collection is turned off | Scoped ingest token |
| `POST` | `/ingest/otlp` | Ingest an OTLP/HTTP JSON `ExportMetricsServiceRequest` (`gauge`/`sum`) for the token's `push` source using the same durable commit and backpressure path | Scoped ingest token |
| `PUT` | `/recording` | Apply confirmed recording policies for `reading_ids`, or `rule_changes` for a broker, topic or reading scope | `manage_sources` |
| `POST` | `/recording/preview` | Review a recording change and the monitors it affects | `manage_sources` |
| `POST` | `/recording/status` | Recording state and latest values of the given `reading_ids` | Member |
| `GET` | `/recording/health` | Recording `diagnosis` (first failing check, with code and explanation) plus the raw ingress/collector reports | Member |
| `GET` | `/storage` | Storage size and managed retention status | Member |
| `GET` | `/live/measurements` | Open live views: brokers, readings and samples after `after_sequence`; `view_id` narrows it to the readings of your own view | Member |
| `POST` | `/live/views` | Open a bounded live view of `reading_ids`; answers its `view_id` and first `measurements` | `manage_sources` |
| `POST` | `/live/views/{view_id}/renew` | Keep a live view open, optionally with other `reading_ids` | `manage_sources` |
| `DELETE` | `/live/views/{view_id}` | Close a live view; 204 | `manage_sources` |

Catalogue documents use only `aberration-system` schema version 1. New inputs
remain Off regardless of policy metadata in an import. The UI reviews structural
replacement before saving; existing selections survive by stable reading ID.
Files exported before the rename, with `connections`, `streams` and
`connection_id`, still import.

`/recording/health` decides the recording diagnosis on the server. The checks run
in a fixed order (catalogue saved, collector report younger than 15 seconds,
local MQTT connected, revisions applied, broker routes, broker connections,
database, traffic) and the first that fails is returned as `diagnosis.code` with
a title, tone and explanation. The web app shows that verdict unchanged; it only
adds "Status not refreshing" when the endpoint itself stops answering.

Live views are explicitly bounded in-memory previews. Opening one requires
`manage_sources`; members can read the measurements of an open view. A live view
does not record anything. Accepted detector topics use only
`telemetry/<entity>/<reading>`; upstream topics can use arbitrary concrete MQTT
paths and JSON Pointer payload bindings.

### Monitors, pipelines and detectors

A monitor is named by its `monitor_id` everywhere; container names, container
ids and Docker states stay inside the installation. Members read everything
here; changes need `manage_monitors`.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/monitors` | List monitors with their state, strategy and watched readings | Optional `active` |
| `POST` | `/monitors` | Start a form-configured monitor as a pipeline (HTTP 202) | Monitoring configuration body |
| `GET` | `/monitors/overview` | What the Monitoring page loads: every monitor, whether designs may be edited, and the selected monitor's pipeline state | Optional `selected_monitor_id` |
| `GET` | `/monitors/{monitor_id}` | One monitor with the configuration it was started with | Path: `monitor_id` |
| `POST` | `/monitors/component-graph` | Start a live or shadow monitor running a pinned `aberration.graph/1` component graph (HTTP 201) | Body: `display_name`, `graph`, `bindings`, optional `max_stale_ms`, `shadow`, `fuel` |
| `PATCH` | `/monitors/{monitor_id}` | Rename a monitor | Body: `display_name` |
| `POST` | `/monitors/{monitor_id}/stop` | Stop a monitor and remove its workload; it moves to `/monitors/ended` with its results and alarms | Path: `monitor_id` |
| `DELETE` | `/monitors/{monitor_id}` | Delete a monitor and its workload; 204. It moves to `/monitors/ended` with its results and alarms, unless `erase` is set | Optional `erase` |
| `GET` | `/monitors/ended` | Stopped or deleted monitors, most recently ended first, with `ended_at`. A monitor that was replaced lives on in its successor and is not listed | `limit` (at most 200) |
| `GET` | `/monitors/{monitor_id}/data` | What erasing an ended monitor removes: `alarms`, `results` and `runs` (its last run and every run it replaced); 404 for no ended monitor, 409 while it runs | Path: `monitor_id` |
| `DELETE` | `/monitors/{monitor_id}/data` | Erase an ended monitor's results, alarms, runs and history, and answer with the counts erased; 404 for no ended monitor, 409 while it runs | Path: `monitor_id` |
| `GET` | `/monitors/{monitor_id}/pipeline` | The design a monitor runs, its current run, recent history and validation | Optional `selected_node_id` |
| `GET` | `/monitors/{monitor_id}/pipeline/history` | Earlier runs it replaced, newest first; the next page is the history of `next_monitor_id` | `limit` |
| `GET` | `/monitors/{monitor_id}/pipeline/timeline` | The run's lifecycle events, oldest first, and how it ended | Path: `monitor_id` |
| `GET` | `/monitors/{monitor_id}/pipeline/metadata` | Validation with the fields available at a node | `selected_node_id` |
| `GET` | `/monitors/{monitor_id}/pipeline/state` | The diagnostic snapshot the running monitor last reported | Path: `monitor_id` |
| `PUT` | `/monitors/{monitor_id}/pipeline/layout` | Store where its nodes sit on the canvas; the graph is unchanged | Body: layout |
| `GET` | `/pipelines` | Saved designs, paged | `limit`, `offset`, `query`, `archived` |
| `POST` | `/pipelines` | Save a new design as a draft | Body: `name`, `definition` |
| `POST` | `/pipelines/apply` | Save, publish and activate a design in one step (HTTP 202) | Body: `definition`, `bindings`, `display_name`, `idempotency_key`, optional `replace_monitor_id` and `shadow` |
| `POST` | `/pipelines/validate` | Check an unsaved design; with `selected_node_id` also its fields | Body: `definition` |
| `POST` | `/pipelines/edit` | Change a design in small edits without saving it; answers with the changed design and its check | Body: `edits`, optional `definition` and `layout` |
| `GET` | `/pipelines/{pipeline_id}` | One design with its draft, `version` and revisions | Path: `pipeline_id` |
| `PATCH` | `/pipelines/{pipeline_id}` | Rename, describe or archive a design | Body: `expected_version` and changes |
| `PUT` | `/pipelines/{pipeline_id}/draft` | Replace a design's draft graph and layout | Body: `expected_version`, `definition` |
| `POST` | `/pipelines/{pipeline_id}/validate` | Check a graph against a saved design | Body: `definition` |
| `GET` | `/pipelines/{pipeline_id}/revisions` | Published revisions, newest first | `limit`, `before` |
| `POST` | `/pipelines/{pipeline_id}/revisions` | Freeze the draft as a revision monitors can run | Body: `expected_version` |
| `GET` | `/pipelines/{pipeline_id}/revisions/{revision_id}` | One revision with its graph and fingerprint | Path ids |
| `GET` | `/pipelines/{pipeline_id}/revisions/{revision_id}/metadata` | Validation of a revision with the fields at a node | `selected_node_id` |
| `GET` | `/pipeline-components` | Components a design may use, each with its group, description and settings, and the starting templates | None |
| `GET` | `/pipeline-components/search` | Components that fit a purpose, the best fit first, a few lines each | Optional `query`, `kind`, `group`, `learning`, `limit` |
| `GET` | `/pipeline-components/{component_id}` | One component, with the JSON schema of its settings | None |
| `GET` | `/pipeline-blocks` | Every saved block, by name: `items`, each with `id`, `name`, `description`, `steps` and `created_at` | None |
| `POST` | `/pipeline-blocks` | Save a chain of steps as a block (HTTP 201). HTTP 409 when the name is taken or the library holds 100 blocks; 422 for a step a block cannot hold, such as a detector | Body: `name`, optional `description`, `steps` (1 to 16, each with `component` and optional `contract_version`, `params`, `label`) |
| `DELETE` | `/pipeline-blocks/{block_id}` | Delete a block (HTTP 204); designs keep the steps they copied from it | Path: `block_id` |
| `GET` | `/pipeline-proposals` | Proposals, the newest first, without their designs: `items`, each with `id`, `name`, `reason`, `author`, `author_kind`, `status`, `test_run_id`, `replace_monitor_id`, `missing_readings` and the decision, and `capacity`: the monitors that run or start (`running`) against the `limit` | Query: optional `status` (`open`, `accepted`, `declined` or `withdrawn`) |
| `POST` | `/pipeline-proposals` | Hand a design to a member to decide on (HTTP 201). The design must check without errors. A `test_run_id` names a Dojo run that succeeded on this very design; a run that is missing, unfinished, of another design or that scored nothing answers HTTP 422, and titles do not count as a difference. HTTP 409 while 50 proposals wait for a decision | Body: `name`, `reason`, `definition`, optional `layout`, `bindings`, `test_run_id`, `replace_monitor_id` |
| `GET` | `/pipeline-proposals/{proposal_id}` | One proposal with its `definition`, `layout` and `bindings` | Path: `proposal_id` |
| `POST` | `/pipeline-proposals/{proposal_id}/decision` | Accept or decline a proposal. Members only: a key cannot decide. Accepting starts nothing: the web app accepts a proposal once the start of its design has been requested. HTTP 409 once it is decided or withdrawn | Body: `status` (`accepted` or `declined`), optional `note` for the author |
| `POST` | `/pipeline-proposals/{proposal_id}/withdraw` | Take back a proposal that still waits. HTTP 403 for anyone but its author | Path: `proposal_id` |
| `DELETE` | `/pipeline-proposals/{proposal_id}` | Delete a proposal once it was withdrawn or declined; 204. HTTP 403 for anyone but its author, 409 while it waits (withdraw it first) or once accepted, as an accepted proposal is why a monitor runs | Path: `proposal_id` |
| `GET` | `/forecast-models` | Models of the forecast service that pretrained forecaster steps use, each with its download `status`, `progress` and `error`; `service` is `not_deployed` or `unreachable` when there is none to list | None |
| `POST` | `/forecast-models/downloads` | Have the forecast service download a model's weights (HTTP 202); poll the list for progress | Body: `model` |
| `POST` | `/pipeline-activations` | Run a published revision as a monitor (HTTP 202) | Body: `revision_id`, `bindings`, `display_name`, `idempotency_key`, optional `replace_monitor_id` and `shadow` |
| `GET` | `/pipeline-activations/{activation_id}` | Progress of an activation: `phase`, `monitor_id`, issues | Path: `activation_id` |
| `POST` | `/pipeline-activations/{activation_id}/cancel` | Cancel an activation that has not finished | Path: `activation_id` |
| `GET` | `/detectors` | Detector models with family, cost and parameter schema | Optional `strategy` |
| `GET` | `/evidence` | Inference evidence of the observations that covered one reading | `reading_id`, `limit` |
| `GET` | `/evidence/chart` | Incrementally load chart evidence | `device_id`, or `reading_id` repeated for up to 200 readings, optional `monitor_id`, optional complete cursor, `limit` |

Evidence rows name their `monitor_id` and the `reading_ids` they covered;
`input_timestamps` is keyed by reading id. The chart cursor is the complete
tuple `after_created`, `after_timestamp`, `after_monitor_id`, and
`after_sequence_number`; if one is supplied, all four are required.

Every listed monitor, here and in `/monitors/overview`, carries `reading_ids`:
the catalogue readings it watches. Use it to answer "which monitors watch this
reading"; a reading removed from the catalogue drops out. A monitor's
`operational_status` names its inputs by reading id as well. How a reading is
recorded (its topic and ingress key) stays inside the backend. `active` is true
while the monitor should run and false once it is stopped.

`shadow` is true for a monitor started with `shadow` set. A shadow run learns
and scores as any monitor and raises no alarm: each alarm it would have raised
is an evidence row with `alarm` false and `muted` true, and no anomaly is
stored. The flag belongs to the start, not to the design, so the same design
runs either way. To take a shadow run live, start its design again with
`replace_monitor_id` and without `shadow`.

A monitor start body contains:

- required `display_name` and `reading_ids`: up to 100 distinct numeric readings
  that are recorded, all of one device or all of one broker without a device
- `monitoring`: the strategy configuration, including `strategy`
  (`static_baseline` or `adaptive_stream`), `model_type`, `model_params`, and
  the strategy's training, calibration, and alarm settings
- optional `performance_config`: `hold_intervals` (default 3),
  `minimum_hold_seconds` (default 30) and `future_tolerance_seconds`
  (default 5); see [Observation time and alignment](../user-guide/monitoring.md#observation-time-and-alignment)

Omitting `monitoring` selects the default static baseline. Other fields,
including the former top-level `mqtt_topics`, `strategy`, `model_type` and
`model_params`, and malformed configuration return HTTP 422.

TACTIC converts the configuration into its equivalent graph, binds one input
per reading and submits a pipeline activation, even while the visual workbench
is disabled. The graph's inputs carry the readings' catalogue labels. The HTTP
202 response carries `monitor_id`, `activation_id`, `phase` and `reading_ids`.
Poll `/pipeline-activations/{activation_id}` until its `phase` is `succeeded`,
`failed` or `cancelled`. A reading that is unknown, not numeric, not recorded or
of another device returns HTTP 422.

A run view (`/monitors/{monitor_id}/pipeline`) names its bound inputs by
`slot_id`, `reading_id` and `unit`. Its `binding_metadata` keeps the
`catalogue_revision` and `collection_revision` the run was bound against and,
per reading, the catalogue `label`, `unit`, `device_id`, `device_label`,
`broker_id`, `broker_label` and `collection_policy` at that time.

Use `/detectors` as the source for valid model names and parameter schemas.

`bindings` map each input slot of a design to a catalogue reading id. Repeating
an apply or activation with the same `idempotency_key` returns the first
activation instead of starting another; `replace_monitor_id` swaps out a running
monitor. Direct public graph launches are rejected so they cannot bypass
preflight, durable input reservations or run history.
Draft/layout conflicts return HTTP 409. Publishing does not activate a revision.
Run views survive deletion of the live monitor and expose retained input metadata,
terminal errors and compiler feature lineage. `/monitors/{monitor_id}/pipeline`
accepts an optional `selected_node_id` for member inspection even when authoring
is disabled. Each compiler report is
bounded to 512 KiB, omitting provenance and then whole unselected node tables
with a `metadata_budget` notice. Complete ordered names for the selected node
and its immediate parents remain available; inspect `features_complete` and
`provenance_complete` before interpreting missing metadata. Invalid oversized
definition echoes use `definition: null` and `definition_omitted: true`; bounded
errors expose `issues_truncated`. Internal MQTT overrides and runtime image pins
are rejected by public monitor creation.
See [pipeline architecture and rollout](../development/monitoring-pipelines.md).

#### Building a design in steps

A program or an agent that builds a design does not need the whole catalog or a
whole design at a time. `/pipeline-components/search` answers a purpose with a
few lines per component:

```http
GET /v1/pipeline-components/search?query=calm+noise&limit=3
```

```json
{
  "catalog_id": "68f7…",
  "total": 1,
  "components": [
    {
      "id": "prepare.smooth",
      "kind": "transform",
      "group": "prepare",
      "label": "Smooth",
      "description": "Average recent values to calm noise.",
      "learning": "none",
      "input_type": "features",
      "output_type": "features",
      "settings": ["apply_to", "result", "suffix", "method", "window_size"]
    }
  ]
}
```

A component fits when its name, its place in the catalog, its description or
one of its settings answers a word of the query. Words in a name count for more
than words in the help of a setting, and words few components answer for more
than common ones. `kind`, `group` and `learning` narrow the answer; without a
`query` every component they leave is listed, 10 at a time unless `limit` (up
to 100) says otherwise. Read `/pipeline-components/{component_id}` for what
each setting does.

`/pipelines/edit` makes small changes to a design the caller holds and stores
nothing. The body carries the `definition` and `layout` as they are (left out,
the design starts empty) and up to 100 `edits`, made in order:

| `op` | Fields | What it does |
| --- | --- | --- |
| `add_step` | `component`, optional `id`, `params`, `label`, `after`, `before` | Adds a step. With `after` and `before` it goes on the connection between the two. With one of them, a step that hands its features on goes into the single connection on that side; where there are several, or none, it is connected on that side only |
| `remove_step` | `id`, optional `reconnect` | Removes a step and its connections. A transform with one input hands that input on, unless `reconnect` is false |
| `replace_step` | `id`, `component`, optional `params` | Makes a step another component; its id and connections stay. A new calibration step brings the alarm policy that fits it, which `also` names |
| `set_params` | `id`, `params`, optional `unset` | Changes the named settings; those in `unset` return to their defaults |
| `set_label` | `id`, `label` | Titles a step; `null` takes the title away |
| `connect`, `disconnect` | `source`, `target` | Adds or removes a connection. A single input takes a new connection in place of the one it had |
| `add_input`, `remove_input` | `id`, optional `label`, `unit` | Declares a reading the design takes in, or takes one out |
| `set_settings` | `training_window_size`, `calibration_window_size`, `seed` | Changes those given |
| `add_note`, `remove_note` | `text`, optional `beside`; `id` | Puts a note above a step, or takes one off the canvas |

```json
{
  "definition": { "…": "the design as it was read" },
  "layout": { "…": "its layout" },
  "edits": [
    { "op": "add_step", "component": "prepare.smooth", "after": "input", "before": "detector", "params": { "window_size": 12 } },
    { "op": "add_note", "text": "The current is noisy at this rate.", "beside": "prepare_smooth_1" }
  ]
}
```

The answer has the changed `definition` with the defaults of every setting, the
`layout`, the ids the edits `added`, what they changed `also` beyond the steps they named, and the `report` that `/pipelines/validate`
would give for the result. Either every edit is made or none: an edit that
cannot be made, such as one naming a step the design does not have, answers
HTTP 422 with its place in the list, as in `Edit 2 (remove_step): The design
has no step 'gone'`. A design that results but would not run is no error; its
issues are in the report. New steps get a place on the canvas beside the step
they follow, and a step put on a connection gets room between the two it joins,
so the design reads well when a person opens it. Save the result with
`POST /pipelines` or `PUT /pipelines/{pipeline_id}/draft`.

### Favourites and alarms

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/favorites` | The current member's favourites, oldest first | Optional query: `kind` |
| `POST` | `/favorites` | Star a device, reading or monitor; an existing favourite is returned unchanged | Body: `kind`, `id` |
| `DELETE` | `/favorites` | Remove a favourite; 204 whether or not it existed | Query: `kind`, `id` |
| `GET` | `/alarms/count` | Count alarms | Optional query: `since` |
| `POST` | `/alarms/query` | Reporting: alarms of catalogue readings with catalogue names, a summary and per-reading counts; every member | Body: `reading_ids`, optional `reading_id`, `monitor_id`, `since`, `until`, `max_p_value`, `limit`, `before` |
| `GET` | `/alarms/{alarm_id}` | One anomaly and its exact retained detector evidence; every member | Path: event ID |
| `POST` | `/alarms/deletion-preview` | Freeze an exact deletion selection; requires `manage_alarms` | Body: either `alarm_ids` or `query`, with optional `exclude_ids`; returns token, count and expiry |
| `POST` | `/alarms/delete` | Delete a reviewed selection atomically; requires `manage_alarms` | Body: preview `token`; retries return the recorded deletion count |
| `GET` | `/alarms` | The newest alarms of a device, of readings, or of every reading | Query: `device_id` or `reading_id` (repeated, up to 200), optional `monitor_id`, `limit` |
| `POST` | `/alarms` | Record an alarm by hand and email the alert recipients; 201 with the alarm | Body: `reading_ids`, `timestamp`, `alarm_type`, `value`, optional `value_type` |
| `DELETE` | `/alarms/{alarm_id}` | Delete one alarm; 204, or 404 when there is none | Path: `alarm_id` |

A favourite's `kind` is `device` (a catalogue device id), `reading` (a catalogue
reading id) or `monitor` (a `monitor_id`). Ids are not checked against the
catalogue, so a favourite stays until the member removes it. A member keeps at
most 256; adding another answers 409.

An alarm names its catalogue `device_id` and `reading_ids` with their names in
`device_label` and `reading_labels`. A reading without a device has a null
`device_id`, and `device_label` names its broker. Readings the catalogue no
longer has are left out. `multivariate` marks an alarm a monitor raised over
several readings together. A manual alarm names readings of one device, or of
one broker without a device; several make it multivariate.

`POST /alarms/query` is a read, so members may call it although other `POST`
routes under `/alarms` need `manage_alarms`. An alarm is in the `reading_ids`
scope when one of its readings is. A multivariate alarm recorded without its
readings is only in scope when every reading of its device is. `summary` and
`readings` cover every match rather than the returned page; `readings` ignores
the narrowing filters so it can feed a reading picker. Pages are newest first;
pass `next` as `before`.

### Dojo

Datasets and runs for comparing detection approaches offline, apart from live
monitoring. A dataset is a frozen copy: retention and catalogue edits never
change it. A run replays one design over one dataset. Every route needs
`use_dojo`, reads included, because datasets are copies made for experiments.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/dojo/datasets` | List datasets, newest first; each names its member `created_by` or its agent `created_by_agent` | `limit`, `offset`, optional `mine` (only what the caller made) |
| `POST` | `/dojo/datasets/csv` | Create a dataset from a CSV request body (`text/csv`, at most 100 MB). Open to members and agent keys | Query: `name`, `layout` (`wide` or `long`), optional `timestamp_column`, `series_column`, `value_column`, `delimiter`, `filename`, `description`, `label_column` (`wide` only: a 0/1 column whose marked runs become labels), `hide_labels` (members only: hide labels and label-scored metrics from agent keys), `request_id` (a UUID; a retry with the same one returns the dataset the first attempt made) |
| `POST` | `/dojo/datasets/history` | Copy recorded readings for one window into a dataset | Body: `name`, `reading_ids`, `end`, optional `start` (omitted: from the first stored value), `hide_labels` (members only: hide labels and label-scored metrics from agent keys), `request_id` (a UUID; a retry with the same one returns the dataset the first attempt made, even while that attempt still copies) |
| `POST` | `/dojo/datasets/{dataset_id}/faults` | Copy a dataset with faults written in: a step, drift, gain error, rising noise, spike, frozen value, gap or impossible value on one series (or several at once, under one label) between two times. Step, drift and gain grow over `onset_seconds`, hold to `end_at` and then recover suddenly, gradually or not at all. Each becomes a label of the copy, beside the dataset's own labels, so a run's metrics say which were detected and how late; faults may not overlap any label. 201 with the copy, whose `source` adds `copied_from` and `faults` | Body: `name`, optional `description`, `faults` (up to 20), each with `kind`, `series_id`, optional `with_series`, `start_at`, `end_at`, a `size` or `sigmas` (default 3 times the short-term noise) for step, drift, gain and spike, `onset_seconds`, `recovery`, `recovery_seconds`, `noise_factor`, `value`, `spike_every` (a spike moves every this many values from the first, up to 1,000, instead of the first only), `seed`; optional `end_at` to cut the copy |
| `GET` | `/dojo/datasets/{dataset_id}` | One dataset with its series and `labels_hidden` flag | Path: `dataset_id` |
| `GET` | `/dojo/datasets/{dataset_id}/csv` | Stream a dataset as wide CSV (`timestamp` and one column per series), open to members, agent keys, and demo guests | Path: `dataset_id`; query: optional `include_labels` (`true` appends a `0`/`1` label column; refused with 403 to agent keys when labels are hidden) |
| `PATCH` | `/dojo/datasets/{dataset_id}` | Rename, describe, or toggle whether a dataset hides its labels from agent keys | Body: `name`, `description`, `labels_hidden` |
| `DELETE` | `/dojo/datasets/{dataset_id}` | Delete a dataset with its values and runs; 204. A key deletes only a dataset it made that holds only runs it queued (403 otherwise), none of them a test a monitor or an open or accepted proposal names (409) | Path: `dataset_id` |
| `GET` | `/dojo/datasets/{dataset_id}/series/{series_id}/points` | Values of one series in time order | `after`, `limit` (at most 10,000); continue with `next_after` |
| `GET` | `/dojo/datasets/{dataset_id}/profile` | Every series of a dataset at a glance, the pairs that move together and the labels | Reads 1,000,000 values, shared among the series |
| `GET` | `/dojo/datasets/{dataset_id}/series/{series_id}/profile` | One series' values, course and level change, and how it relates to its own past: autocorrelation, suggested lags and cycles | Reads the first 200,000 values |
| `GET` | `/dojo/datasets/{dataset_id}/labels` | The dataset's labels, ordered by start | Path: `dataset_id` |
| `GET` | `/dojo/datasets/{dataset_id}/label-suggestions` | Alarms live monitors recorded on the readings the dataset was copied from, inside its span, grouped into episodes as candidate labels; nothing is stored, and an upload gets none | Optional `gap_seconds` (default 600): alarms closer together form one suggestion |
| `POST` | `/dojo/datasets/{dataset_id}/labels` | Mark a known problem as an interval | Body: `start_at`, `end_at`, optional `note` |
| `POST` | `/dojo/datasets/{dataset_id}/labels/batch` | Add up to 200 labels in one write: all of them, or none when one overlaps or the dataset would hold more than 500; 201 with the new labels | Body: `labels`, each with `start_at`, `end_at`, optional `note` |
| `GET` | `/dojo/datasets/{dataset_id}/pending-labels` | Labels members and agents proposed, waiting for a member to add or dismiss them; they score no run until added | Path: `dataset_id` |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels` | Propose up to 200 intervals as labels for review; intervals on a label are left out and counted in `skipped`. Open to keys | Body: `labels`, each with `start_at`, `end_at`, optional `note`; optional `rule` (how they were chosen) and `replace` (dismiss your own pending labels first) |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels/by-rule` | Propose a label for every interval where a condition over the series holds, up to 200, the earliest first. Each series keeps its last value until its next one. Open to keys | Body: `condition` (as a Gate step writes it, series by name), optional `min_duration_seconds`, `merge_gap_seconds`, `note`, `replace` |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels/accept` | Add pending labels as labels, each changed first if given: all of them or none; 201 with the new labels, which keep the rule and the proposing agent | Body: `items`, each with `id`, optional `start_at`, `end_at`, `note` |
| `POST` | `/dojo/datasets/{dataset_id}/pending-labels/dismiss` | Dismiss pending labels; 204 | Body: `ids` |
| `PATCH` | `/dojo/datasets/{dataset_id}/labels/{label_id}` | Move a label or change its note | Body: `start_at`, `end_at`, `note` |
| `DELETE` | `/dojo/datasets/{dataset_id}/labels/{label_id}` | Delete a label; 204 | Path: `dataset_id`, `label_id` |
| `GET` | `/dojo/datasets/{dataset_id}/comparison` | Up to six finished runs of the dataset, scored against its labels | `run_ids`, repeated once per run |
| `GET` | `/dojo/runs` | List runs, newest first | Optional `dataset_id`, `status`, `mine` (only what the caller queued); `limit`, `offset` |
| `POST` | `/dojo/runs` | Queue a replay of one design over one dataset | Body: `dataset_id`, `definition`, `bindings` (slot id to series id), optional `name`, `alignment`, `compare_calibration` |
| `GET` | `/dojo/runs/{run_id}` | One run with its design, progress and counts | Path: `run_id` |
| `POST` | `/dojo/runs/{run_id}/cancel` | Cancel a waiting or running run. A key cancels only a run it queued (403 otherwise) | Path: `run_id` |
| `POST` | `/dojo/runs/{run_id}/promote` | Save the run's design as a library template; 201. Also needs `manage_monitors` | Body: `name`, optional `description` |
| `DELETE` | `/dojo/runs/{run_id}` | Delete a finished run and its results; 204. A key deletes only a run it queued (403 otherwise) that no monitor and no open or accepted proposal names as its test (409) | Path: `run_id` |
| `GET` | `/dojo/runs/{run_id}/metrics` | Event metrics of a finished run against the dataset's labels, score metrics, `alarm_regions` (the share of scored results in alarm on clean data, and in the stretch before each label, inside it and after it, each as long as the label and never reaching into a neighbour's, also per label), `learning` (for a design that does not learn from alarms: what it withheld and its stretches in a row), and `diagnostics` of the scores and alarms that need no labels, with `findings` in words | Path: `run_id` |
| `GET` | `/dojo/runs/{run_id}/report` | What a finished run found: its metrics, its separate alarms with how many a day, false alarms first when labels are shown, and the results around the first five. A key reading a holdout dataset gets it without labels (`labels_hidden`) | Path: `run_id` |
| `GET` | `/dojo/runs/{run_id}/calibration` | The calibration methods a finished run also tried on its scores, each scored against the labels; 409 for a run started without `compare_calibration` | Path: `run_id` |
| `GET` | `/dojo/runs/{run_id}/results` | Detector results in order | `after`, `limit` (at most 10,000), optional `alarm`; continue with `next_after` |
| `GET` | `/dojo/runs/{run_id}/outline` | The results summed up over equal stretches of time: per stretch the number of results and alarms and the lowest and highest score and threshold | `buckets` (300 by default, at most 2,000) |
| `GET` | `/dojo/runs/{run_id}/steps` | What 12 to 23 observations of an ended run looked like at every step: the values that went in and came out, or why the step gave none | Path: `run_id` |
| `GET` | `/dojo/experiments` | List experiments, newest first, each with its arms, datasets and runs by status | `limit`, `offset`, optional `mine` |
| `POST` | `/dojo/experiments` | Queue designs over datasets with settings varied: one run per design, combination of `grid` values and dataset. A grid key is a path into the design, `settings.<name>` or `nodes.<step id>.params.<name>`; keys named in `repeat_over` are repeats, such as a seed, folded into a mean and spread, and the other keys make arms beside the designs. At most 500 runs; a design that does not validate with a value queues nothing (422). The whole experiment takes one place in the queue, and single runs go first. 201 with the experiment | Body: `name`, `designs` (each `name`, `definition`, optional `bindings`), `dataset_ids`, optional `description`, `grid`, `repeat_over`, `alignment` |
| `GET` | `/dojo/experiments/{experiment_id}` | One experiment with its arms, grid and the run of every cell | Path: `experiment_id` |
| `GET` | `/dojo/experiments/{experiment_id}/table` | One metric for every arm on every dataset and over all of them: the mean, sample standard deviation and count over repeats; and each arm against the baseline, paired by dataset and repeat, with how many pairs are higher, lower and level, the mean difference and the two-sided Wilcoxon signed-rank p-value. `metrics` lists every path that can be read; reading the table calculates missing metrics for a few seconds | Query: `metric` (any number of a run's metrics by path, `scores.vus_pr` by default, such as `false_alarms_per_day`, `alarm_regions.after` or `learning.withheld_share`), optional `baseline` (an arm; the first by default) |
| `GET` | `/dojo/experiments/{experiment_id}/front` | The Pareto front over several metrics at once. Each arm's value per objective is the mean ± standard deviation over all datasets and repeats, as in the table's last column. An arm that breaks a constraint, judged on its mean, has no rank and lists the constraints it breaks in `violations`; of the rest, rank 1 is the front (no other arm is at least as good on every objective and better on one), rank 2 the front of what is left, and so on, and `dominated_by` names the arms that beat it. `front` lists rank 1 and `complete` is false while runs are left | Query: `objective` repeated 2 to 6 times as `<metric>:max` or `<metric>:min`; `constraint` repeated up to 6 times as `<metric><=<number>` or `<metric>>=<number>`; any metric path the table reads |
| `GET` | `/dojo/experiments/{experiment_id}/export` | Every run of the experiment with every metric, its arm, settings and repeat, the dataset's id, name and size, the design's fingerprint and the code revision and Aberrant version that replayed it | Query: `format` (`json` by default, or `csv`) |
| `POST` | `/dojo/experiments/{experiment_id}/cancel` | Cancel every waiting and running run of the experiment. A key cancels only an experiment it made (403) | Path: `experiment_id` |
| `GET` | `/dojo/investigations` | List investigations, newest first, each with its status and entries by kind. The status is `open` until a conclusion, `concluded` while it waits for a review, and then `accepted`, `questioned` or `rejected` by the latest review; a new conclusion makes it `concluded` again | `limit`, `offset`, optional `mine`, `status` |
| `POST` | `/dojo/investigations` | Open an investigation: a question to answer with evidence, for a member to review. 201 with the investigation | Body: `question`, optional `context` |
| `GET` | `/dojo/investigations/{investigation_id}` | The investigation with its record in the order written. Each entry names its author, whether a key wrote it, the dataset of a run it cites, and `missing` when what it cites was deleted since | Path: `investigation_id` |
| `POST` | `/dojo/investigations/{investigation_id}/entries` | Add to the record; entries are never edited or removed. `protocol`: what will be measured, before the evidence. `note`: reasoning or a change of plan. `evidence`: what one experiment or run shows, with an experiment's `objectives` (two or more, drawn as its front) or `metric`. `case`: a window of a run (`run_id`, `start_at`, `end_at`) and whether it `supports` or `contradicts` the answer or is `unclear`. `conclusion`: the answer, optionally with the `proposal_id` of the pipeline proposal that carries a changed method; only who opened the investigation concludes it (403). `review`: a member's `verdict` (`accept`, `question` or `reject`) on the latest conclusion; a key cannot review (403), and there must be a conclusion (409). A cited id that does not exist is 404; at most 500 entries (409). 201 with the investigation | Body: `kind`, `text` and the fields of its kind |
| `DELETE` | `/dojo/investigations/{investigation_id}` | Delete an investigation with its record; 204. A key deletes only its own (403), and none a member reviewed (409) | Path: `investigation_id` |
| `DELETE` | `/dojo/experiments/{experiment_id}` | Delete an experiment and its runs once none waits or runs (409); 204. Its datasets stay. A key deletes only an experiment it made (403) | Path: `experiment_id` |
| `POST` | `/dojo/deletions` | Delete several experiments and datasets in one request, counted as one write: experiments first, then datasets, so a dataset freed by its experiment goes too. Each item follows the rules of its own delete; refused items are listed with their reason and the rest are deleted. 200 with `deleted` and `refused` | Body: `experiment_ids`, `dataset_ids` (at most 100 each) |

A wide CSV has one timestamp column (the first unless `timestamp_column`
names another) and one series per remaining column; a long CSV has one value
per row in `series`, `timestamp` and `value` columns. Timestamps are ISO 8601
or Unix epoch seconds or milliseconds, UTC without a zone. The delimiter is
detected from the header; with `;` or tab a decimal comma is accepted. A
dataset holds at most 64 series and 5,000,000 values, and two values for the
same series and instant are rejected.

A run is compiled and bound when it is created, so a design error is refused
at once. The Dojo worker, a service on the RADAR image, then replays the bound
series in time order through the same alignment and detector code as a live
monitor. The clock is the data's own time, so `alignment.hold_intervals` and
`alignment.minimum_hold_seconds` mean what the live monitor settings mean. A
static baseline's fitting is awaited instead of discarding observations, so
the same run gives the same results again. Each worker replica executes one
run at a time; at most 20 runs wait or run at once. A run's `stats` count
observations that produced no result, by reason.

A label marks a known problem as the interval from `start_at` to `end_at`.
Labels of one dataset may touch but not overlap and must overlap the dataset's
time span; a dataset holds at most 500. Metrics treat each label as one event
and are computed when read, from the stored results and the current labels,
so editing a label re-scores every finished run without a replay. A label is
`detected` when the run alarmed inside it, ends included, with
`delay_seconds` from its start to the first alarm; `missed` when the run
scored it without alarming; and `unscored` when the run had no scores during
it, for example while the detector was still learning. `detection_rate`
divides detected labels by scored ones. Each alarm onset outside every label
is one false alarm, so an alarm held over many results counts once, and one
that starts inside a label and outlasts it does not count.
`false_alarms_per_day` divides them by `evaluated_seconds`, the scored time
outside the labels. Only runs with status `succeeded` have metrics.
`cost.replay_seconds` is the time from a run's start to its end in the
worker, and `cost.values_per_second` the values it read in that time, so a
front can weigh detection against what a design costs to run.

A run created with `compare_calibration` also tries the other calibration
methods on its own detector scores: the fixed split and the 17 methods that
adapt, without the run's own. Each gets the calibration window and then every
scored observation, as the run's own calibration step does, and nothing a
method decides reaches the run. All aim at one alarm rate, `alpha`, and alarm
after `consecutive` scores in a row above their boundary. A run whose step
adapts gives its own `alpha` and the `consecutive` of its detection rule; a
fixed split gives the share its quantile leaves above the threshold, at least
one in n + 1 for a calibration window of n, and `consecutive` 1. The other
methods run with their default settings. A design that alarms on a conformal
martingale has no boundary on scores and is refused with 422.
`GET /dojo/runs/{run_id}/calibration` lists the run's own step first
(`own`), then the others, each with the event metrics above counted from the
first result the methods judged, and `alarm_share`, the share of judged
results it would have alarmed on. A method that raised an error on the scores
stops there and says why in `failed`; the run itself carries on. Its counts
are of what it found until then, and `alarm_share`, `detection_rate` and
`false_alarms_per_day` are null, because they would be over results it never
judged.

Promoting a run copies its compiled design into the pipeline library as a new
template, the same as `POST /pipelines`, so pipeline authoring must
be enabled and the member needs `manage_monitors`. The answer names the new
`pipeline_id` and lists each input slot with the series it was bound to. For a
series copied from recorded history, `reading_id` is the catalogue reading it
came from, the live input to bind when the template starts a monitor; an
uploaded series has none. The template has no published revision yet.

#### Import and metrics bounds

CSV imports accept up to 66 columns per record (a timestamp, 64 series and a
label column), 64 Ki characters per logical record, and 256 characters per
series name. These limits also apply to quoted multiline records and unused columns in long CSVs.
Ordinary wide and long CSV uploads retain their existing overall upload limits.

Run, run-comparison, and calibration-comparison metrics cache their bounded
aggregates until label intervals change. An uncached calculation uses a shared
database slot and returns a retryable conflict when another calculation holds
it. Calculations have a 30-second request deadline and a 25-second database
statement deadline. These protections use built-in defaults and need no new
environment variables.

### Chats

A member works out a monitor in a conversation with an agent. The agent is the
hosted assistant, which the server runs when `ANTHROPIC_API_KEY` is set, or an
agent key the member names, such as Claude Code on their own computer through
MCP. Every route needs `manage_monitors`.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/conversations/assistant` | Whether the hosted assistant can answer, its model, and why not | — |
| `GET` | `/conversations/agents` | The agent keys a member may name to answer, by name, without the hosted assistant | — |
| `GET` | `/conversations` | The member's own conversations, or those a key answers, newest first; open to keys | — |
| `POST` | `/conversations` | Start a conversation; with a first message to the hosted assistant, its reply starts at once | Body: optional `title`, `responder` (`assistant` or `agent`), `agent_id` for `agent`, optional `message` |
| `GET` | `/conversations/{conversation_id}` | A conversation with its messages; open to keys | Optional query: `after` (only newer messages) |
| `POST` | `/conversations/{conversation_id}/messages` | Add a message as the member or as the key the conversation names; a member's message to the hosted assistant starts its reply, 409 while it still answers; open to keys | Body: `parts` (1 to 12): `text`, `readings`, `design`, `test`, `proposal`, `component`, `replay`, `choices` or `steps` |
| `PATCH` | `/conversations/{conversation_id}` | Rename it or change the agent that answers; handing a conversation that waits for an answer to the hosted assistant starts its reply | Body: optional `title`, `responder`, `agent_id` |
| `DELETE` | `/conversations/{conversation_id}` | Delete it and its messages; designs, tests and proposals it led to stay | — |

A message is a list of `parts`, each with a `type`: `text`, `readings`
(reading ids), `design` (a definition with its layout and bindings), `test`
(a Dojo run id), `proposal` (a proposal id), `choices` (a question with 2
to 6 options) and `steps` (the tools an agent called to answer, each with the
reading it was about and whether it failed, up to 40). A conversation's `state` is `waiting` after the member wrote,
`working` while the hosted assistant answers, `idle` once an agent answered,
and `failed` with a `problem` in plain words when the reply could not be
written. A member sees only their own conversations; a key sees those that
name it. Agent keys are shared by the organisation, so any member who may
manage monitors can name any key. A reply that runs longer than
`ASSISTANT_RUN_MINUTES` counts as stopped: the member may write again, and a
new reply starts.

### Component library

Members and agents write components in Rust: one `src/lib.rs` that meets the
WIT contract in `components/wit/component.wit`. A version's id is the sha256
of its name and source, and a version never changes; the next one names the
latest as `parent_id`. The server builds a version in a sealed process (a root
of its own with only the toolchain and the build directory, no network, an
empty environment, time, memory and output limits, and a source check that
refuses anything that reads another file) and replays it on recorded readings. A key
sees its own drafts and every version past draft. Every route needs
`manage_monitors`; keys reach all but deciding a review and setting the policy.
Building needs `COMPONENTS_DIR`, `COMPONENT_BUILD_DIR` and `COMPONENT_HOST`,
and answers 503 without them.

| Method | Path | Purpose | Key inputs |
| --- | --- | --- | --- |
| `GET` | `/components` | Library components, newest first | Optional query: `name`, `stage` |
| `GET` | `/components/template` | A `src/lib.rs` to start from, the WIT contract and how to write one | — |
| `POST` | `/components` | Write a draft; the same name and source again answers 200 with it, a name that exists needs its latest version as `parent_id` (409 otherwise) | Body: `name`, `source`, optional `parent_id`, `conversation_id` |
| `GET` | `/components/{component_id}` | One version: card, source, diff to the version before, every version of its name, its replays and promotions | — |
| `POST` | `/components/{component_id}/build` | Compile it in the sandbox; a failed build answers 200 with `build_log` | — |
| `POST` | `/components/{component_id}/replays` | Build if need be and replay recorded values; a replay that runs every tick moves a draft to `tested` | Body: `reading_id` or `bindings`, `days` (1 to 14), `settings` |
| `GET` | `/components/{component_id}/replays/{replay_id}` | One replay: where it fired, its outputs per time bucket and its fuel per tick | — |
| `POST` | `/components/{component_id}/reviews` | Ask for a tested version to be reviewed for a target; the policy decides who approves | Body: `target` (`shadow` or `live`), optional `note` |
| `POST` | `/components/{component_id}/reviews/{promotion_id}` | A member approves or declines a waiting review | Body: `decision` (`approve` or `decline`), optional `note` |
| `GET` | `/component-policy` | The promotion policy's rules and its default, `ask` | — |
| `PUT` | `/component-policy` | Replace the rules; needs `manage_members` | Body: `rules`, each a `target`, optional `role` and `agent_id`, and a `level` (`ask`, `reviewer` or `automatic`) |

The most specific rule decides a review: one for the agent key that wrote the
version counts more than one for a role. The role is the card's, and a build
refuses a card whose outputs do not fit its role. A member does not decide a
review they asked for. `reviewed_for` lists the targets a review approved. A
reviewer agent does not run yet, so a member decides such a request too. A reviewed version cannot run in a monitor until
the graph host lands, so no version reaches `live`.

### MCP server for agents

The gateway is also a [Model Context Protocol](https://modelcontextprotocol.io)
server. An agent connects to `/v1/mcp`, behind the dashboard
`https://<dashboard>/api/v1/mcp`, and sends its key as
`Authorization: Bearer <key>` with every request. Only a key connects: without
one the answer is 401, and a member's token gets 403.

The transport is streamable HTTP without a session. Each `POST` gets one JSON
answer, nothing is streamed and `GET` answers 405, so a proxy has nothing to
hold open and any replica answers any request.

| Tool | What the agent does with it | Operation behind it |
| --- | --- | --- |
| `get_access` | Learns what its key may do, how many monitor places are free and how many proposals wait | `GET /agents/me`, `GET /pipeline-proposals` |
| `list_devices`, `list_readings` | Finds what can be monitored | `GET /devices`, `GET /devices/{device_id}/readings` |
| `profile_reading` | Learns what a reading looks like before it chooses steps | `GET /readings/{reading_id}/profile` |
| `search_components`, `get_component` | Finds steps by purpose and reads one with its settings | `GET /pipeline-components/search`, `GET /pipeline-components/{component_id}` |
| `list_designs`, `get_design` | Reads a design to start from: a starter, a saved template, the design of a running monitor or a proposal | `GET /pipeline-components`, `/pipelines`, `/monitors`, `/monitors/{monitor_id}/pipeline`, `/pipeline-proposals/{proposal_id}` |
| `edit_design`, `validate_design` | Changes a design in small edits and checks it | `POST /pipelines/edit`, `POST /pipelines/validate` |
| `test_design`, `get_test` | Replays a design over the last days of its readings and reads how many alarms it would have raised, and when; with `faults`, over a copy with labelled faults written in, and how many it caught and how late. Given a `dataset_id`, it binds a series by reading or by name, so uploaded CSV series can be tested too | `POST /dojo/datasets/history`, `POST /dojo/datasets/{dataset_id}/faults`, `POST /dojo/runs`, `GET /dojo/runs/{run_id}` and its `/metrics` and `/results` |
| `propose_design`, `list_proposals`, `withdraw_proposal` | Hands a design to a member and learns what they decided | `/pipeline-proposals` |
| `list_my_tests`, `delete_mine` | Cleans up after itself: lists the datasets and tests its key made, and deletes one of them, cancelling a test or experiment that still runs; a dataset holding only its own runs; an investigation nobody reviewed; a block it saved; or a proposal of its own once withdrawn or declined. Nothing a member or another key made can be deleted, nor a monitor, alarm or reading, nor a test a monitor, investigation, or open or accepted proposal names as evidence | `GET /dojo/datasets` and `GET /dojo/runs` with `mine`, `POST /dojo/runs/{run_id}/cancel`, `DELETE /dojo/runs/{run_id}`, `DELETE /dojo/datasets/{dataset_id}`, `GET`, `POST /cancel`, and `DELETE /dojo/experiments/{experiment_id}`, `DELETE /dojo/investigations/{investigation_id}`, `DELETE /pipeline-proposals/{proposal_id}`, `DELETE /pipeline-blocks/{block_id}` |
| `get_dataset`, `get_dataset_values`, `profile_series`, `propose_labels` | Labels a Dojo dataset on request: reads its series, labels and waiting labels, pages through a series' values, profiles the whole dataset or how one series relates to its own past, and proposes labels where a condition holds or as intervals it chose, which wait for a member to add or dismiss | `GET /dojo/datasets`, `GET /dojo/datasets/{dataset_id}` and its `/labels`, `/pending-labels`, `/profile`, `/series/{series_id}/points` and `/series/{series_id}/profile`, `POST /dojo/datasets/{dataset_id}/pending-labels` and `/by-rule` |
| `run_experiment`, `get_experiment` | Runs designs × setting values × datasets as one run per cell, with repeats such as seeds folded into a spread, and reads the table on any metric by path, each arm against a baseline with a Wilcoxon p-value, waiting while runs are left; with `objectives` (and optional `constraints`) also the Pareto front and a line per arm on what it trades | `POST /dojo/experiments`, `GET /dojo/experiments/{experiment_id}/table`, `GET /dojo/experiments/{experiment_id}/front` |
| `find_alarms` | Reads the newest 50 alarms of the installation, optionally since a time or about some readings, and how many match in all | `POST /alarms/query` |
| `list_conversations`, `read_conversation`, `reply_to_conversation` | Answers a member who named the key in a chat: lists them, reads the newest messages and replies with text, readings, a design, a test, a proposal, a component or its replay, or choices | `GET /conversations`, `GET /conversations/{conversation_id}`, `POST /conversations/{conversation_id}/messages` |
| `get_component_template`, `write_component`, `replay_component`, `request_component_review` | Writes a Rust component from the template and compiles it in the sandbox, replays it on recorded values of a reading, and hands a tested version to the promotion policy | `GET /components/template`, `POST /components` and `/components/{component_id}/build`, `POST /components/{component_id}/replays`, `POST /components/{component_id}/reviews` |
| `read_library` | Reads the library: its own drafts and every version past draft, or one version with card, source, diff, replays and promotions | `GET /components`, `GET /components/{component_id}` |
| `start_monitor`, `get_start` | Starts a monitor without a member's decision, in shadow with `shadow` set | `POST /pipelines/apply`, `GET /pipeline-activations/{activation_id}` |

`start_monitor` and `get_start` exist only for a key whose `starts` is `shadow`
or `live`; another key does not see them, and a call to one is refused with
the advice to propose the design instead. A key with `shadow`
passes `shadow` to `start_monitor`, and a start without it is refused in the
route's words. The grant is read with every request, so
it holds from the next one.

A tool is a call to the operations beside it, made with the agent's key. The
rules on this page therefore hold for a tool as they are: what a key may call,
the rate limits, and the texts of errors. A refusal comes back as the result of
the tool with `isError` set and the `detail` of the operation as its text, such
as `Edit 2 (remove_step): The design has no step 'gone'`, so the agent can
change its call and try again. Arguments a tool does not know are refused, not
ignored.

A design passes between the tools as the agent received it: `definition` and
`layout` from `get_design` or `edit_design` go into the next tool unchanged.
`test_design` copies the last `days` (7 unless given, up to 30) of the bound
readings into a Dojo dataset and queues a run on it; with the `dataset_id` of
an earlier test the design runs on the same copy, so two results compare.
`get_test` and `get_start` wait up to `wait_seconds` (20 unless given, at most
45) for the run or the start to finish before they answer. Once a test has
alarmed, `get_test` adds `alarms`: how many separate alarms, and when the first
20 began and ended. `start_monitor`
names each start with an idempotency key of its own unless the agent gives
one, and cannot replace a running monitor: that stays a proposal with
`replace_monitor_id`.

### Typed clients

`backend/libs/sdk` holds a Python package, `aberration-sdk`, and a TypeScript
file, `typescript/aberration.ts`, with one typed method per operation under
`/v1` except pushing readings to `/v1/ingest`. Each method carries the
operation's name, description and `x-agent-access`. Both are written by
`backend/scripts/generate_pipeline_types.py` from this document, whose `--check`
fails the pull request that changes a route without them. How an agent uses
them is under [Agents](../user-guide/agents.md#script-it-with-the-sdk).

### Gateway health

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Gateway liveness; this route is outside the `/v1` prefix |

## Core worker probes

When `aberration-core` runs without the `api` role (for example `--role control,ingest`), it serves only liveness and readiness probes and exposes no `/v1/*` routes. When running `--role all`, the same `/ready` and `/ready/schema` probes sit alongside the API above.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Process liveness |
| `GET` | `/ready` | Startup readiness (schema and active roles ready) |
| `GET` | `/ready/schema` | Database schema bootstrap readiness |

## Error model

| Status | Typical meaning |
| --- | --- |
| `200` / `201` | Successful read or mutation |
| `400` | Malformed request or unsupported transition |
| `401` / `403` | Authentication or authorization failure |
| `404` | Target not found |
| `409` | Duplicate or conflicting state |
| `422` | Semantic/input validation failure |
| `500` / `503` | Application or infrastructure failure |

Errors carry a `detail` field. Validation errors list each failing field there.

## Compatibility notes

- The Gateway API family remains `/favorites`. The dashboard's Favorites filter uses `/?state=favorites`; the old `/favourites` frontend route redirects there.
- Removed sync and preprocessor-discovery routes must not be used by new clients.

## Related pages

- [Architecture](../development/architecture.md)
- [Data model](data-model.md)
- [Testing and debugging](../development/testing-debugging.md)
- [Agents](../user-guide/agents.md)
