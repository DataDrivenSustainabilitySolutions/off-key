# Architecture overview

This page describes the current production-oriented architecture in the repository.
For the big picture first, read [How aberration works](../how-it-works.md).

## When to use this page

Use this page to understand how services depend on one another, how data flows end to end, and where to triage failures.

## System shape

The platform runs as a few containers that share one database:

Visual monitor designs, numerical compilation, activation claims and recovery
contracts are described in [Monitoring pipelines](monitoring-pipelines.md).

- `frontend` (React): user-facing UI.
- `core` (`aberration-core`, FastAPI): the consolidated backend runtime with
  composable `--role all | api | control | ingest | migrate` modes. By default
  (`--role all`), it bootstraps the schema on startup, serves the HTTP/MCP API
  under `/v1`, runs direct telemetry collection, runs pipeline activations, and
  keeps RADAR workloads in step. Worker-only roles (`control`, `ingest`) serve
  only `/health`, `/ready`, and `/ready/schema`.
- `mqtt-radar`: anomaly workload image; the RADAR pool leases monitor rows from
  the database and runs each as a child process.
- `dojo-worker`: replays Dojo runs from the RADAR image; each replica runs one
  run at a time.
- `forecast`: pretrained forecasting models for forecaster steps; RADAR and Dojo
  workers ask it for forecasts. Opt-in locally (the `forecast` Compose profile);
  see [Forecast service](../operations/forecast-service.md).
- `timescaledb` (PostgreSQL + TimescaleDB): operational persistence.
- `source-broker`: deterministic local source telemetry broker.
- `mailpit`: local mail capture for authentication flows.

## Service responsibilities and interplay

| Service | Owns | Reads from | Writes to | Critical dependencies |
| --- | --- | --- | --- | --- |
| Frontend | User workflows and UI state | Core API `/v1` | Browser state | `core`, reached through `/api` on the frontend's own origin |
| Core (`aberration-core`) | Schema bootstrap, HTTP/MCP route contract, membership, catalogue, live views, direct source collection, push ingest, pipeline activations and RADAR reconciliation | Database, external MQTT brokers, HTTP sources, push clients, model catalogue | Database schema, `telemetry`, `collection_state`, RADAR workload rows | Database |
| RADAR pool (`mqtt-radar`) | Online anomaly detection | The telemetry log and workload rows | Monitoring evidence, anomalies and checkpoints | Database, model initialization |
| Dojo worker | Offline replay of queued Dojo runs | Dojo datasets and run configuration | Run status, progress and results | Database |
| TimescaleDB | Relational and time-series persistence | Write-capable services | Query results | Storage and schema readiness |

## End-to-end flows

### 1. Authentication and session flow

1. The frontend calls the authentication routes under `/v1/auth`.
2. The API checks credentials against the database in the same process.
3. Password hashes and verification state are resolved through database-backed services.
4. Verification and reset emails use the configured SMTP service; local mode uses Mailpit.
5. The frontend stores the bearer token and attaches it to later API calls.

### 2. Telemetry ingestion flow

1. A member with `manage_sources` saves broker, entity, topic and payload-field definitions through Sources. A broker entry is an MQTT broker or an HTTP API with request paths in place of topics.
2. Collection is explicitly enabled for chosen readings; saving definitions alone does not select them.
3. Core's direct collector (the `ingest` role) subscribes to selected upstream MQTT topics, or polls selected HTTP request paths with `GET`, using operator-provisioned networking and credentials. A `push` source instead sends its readings to `POST /v1/ingest` or `POST /v1/ingest/otlp` with a source-scoped token.
4. The collector decodes admitted readings, applies collection policy in a bounded buffer, and commits numeric history (the telemetry log) and latest state atomically to TimescaleDB. Push ingest answers only after the same commit.
5. RADAR reads each monitor's readings from the telemetry log by `log_seq`; a `telemetry/<entity>/<reading>` name identifies the stored stream. The API serves stored history and live monitoring evidence to the UI.

See [Collection](../operations/system-collection.md) for revision transitions and limits.

### 3. Monitoring lifecycle flow

1. An operator selects sensors and a strategy in the frontend.
2. The frontend calls the monitor routes under `/v1/monitors`.
3. The API validates the request, persists the desired state and lifecycle
   version, and claims the selected sensors in the same transaction. Pending and
   stopping monitors keep their sensor claims until reconciliation confirms the
   change.
4. TACTIC (core's `control` role) writes the monitor's `radar_workloads` row.
   Reconciliation finishes interrupted starts and removes rows whose monitor was
   stopped or deleted in the meantime.
5. A RADAR child checks the persisted desired state and lifecycle version before
   it starts its detector, so a start that arrives after a stop or delete exits
   without monitoring. The child runs either the static-baseline or the
   adaptive-stream lane.
6. Runtime state and processing stages are surfaced through the API.

Monitors and preflight jobs are rows of `radar_workloads`. TACTIC writes the
row; replicas of the RADAR pool (`mqtt-radar`) lease rows pinned to their own
image with `FOR UPDATE SKIP LOCKED` and run each as a child process. A replica
renews its leases every poll and kills its children if it cannot renew for half
the lease, so no row runs twice. TACTIC has no Docker access.

Reconciliation reads the workload rows and applies observations in short row
transactions after checking the workload generation again, preserving newer
runtime heartbeats. A running row whose lease lapsed reads as pending until
another replica claims it. Stopping sets the row's intent to stop and waits
until the pool reports the child ended before releasing the input claim; only
then is the row removed. See [RADAR deployment capacity](../operations/radar-capacity.md).

Collection changes persist stop intent and release catalogue locks while affected
workloads stop. They recheck both catalogue and collection revisions before
applying the prepared change. A concurrent edit rejects the stale change while
completed monitor stops remain durable.

### 4. Evidence and anomaly flow

1. RADAR reads each monitor's readings from the telemetry log by `log_seq`.
2. The configured strategy calculates scores, p-values where applicable, and tracker evidence.
3. Evidence is written to `monitoring_evidence`; threshold crossings produce `anomalies` records.
4. The frontend retrieves service state, evidence, counts, and events through the API.

## Startup order and readiness

Local Compose starts everything with one command; its `depends_on` health
conditions form one chain:

- `timescaledb` → `core` (`/ready` once schema bootstrap, control loops, direct
  collector, and API have started) → `frontend`, `mqtt-radar`, and `dojo-worker`.

Production Swarm has no start order; the release gates on
`infra/scripts/check_application.py` instead.

Core `/health` reports liveness; `/ready/schema` reports schema bootstrap completion; `/ready` reports full role startup readiness.

## Service-to-service HTTP contracts

| Caller | Callee | Critical paths | Purpose |
| --- | --- | --- | --- |
| Frontend | Core API | `/v1/auth/*`, `/v1/catalogue*`, `/v1/devices*`, `/v1/readings/*`, `/v1/monitors/*`, `/v1/pipelines/*`, `/v1/pipeline-*`, `/v1/detectors`, `/v1/evidence*`, `/v1/alarms*` | Primary user contract |
| Health tooling | Core | `/health`, `/ready`, `/ready/schema` | Process liveness, schema readiness, and full role readiness |
| Release gate | Every service | `infra/scripts/check_application.py` | Production readiness after deployment |

The frontend's types of what the API reads and answers come from the API's own
OpenAPI document: `backend/scripts/generate_pipeline_types.py` writes
`frontend/src/types/api.generated.ts` beside the pipeline and Dojo contracts,
and stops when a route has no typed answer. A model that the API answers with
marks every field it always sends as present, so the frontend does not guess
which fields may be missing. `make check` and CI fail when the file is stale.

## Failure modes and recovery checkpoints

| Symptom | Likely breakpoint | First checks |
| --- | --- | --- |
| Frontend loads but has no data | API database path | API health and logs, database health |
| Monitoring start fails | Model validation, sensor ownership, or no pool replica for the pinned image | Core `/ready` and logs, `mqtt-radar` logs, `/v1/detectors`, active monitors |
| Telemetry is missing | Source, payload decoding in the collector, or database write | Source publish, collection status on **Sources**, core logs, database health |
| Evidence is absent | RADAR workload or telemetry log | Service list, RADAR logs, recent telemetry rows |
| Authentication email is missing | SMTP configuration | Mail service logs and `EMAIL_*` transport settings |

## Deployment context

- **Local default:** `docker compose up -d --build` (loads `docker-compose.override.yml` for container names, ports, file sync and reload)
- **Self-hosted appliance:** `compose.appliance.yml`
- **Swarm:** `infra/stack/docker-compose.swarm.yml` with the production overlays in `infra/stack/`

See [Deployment modes](../operations/deployment-modes.md) for operational commands.

## Aberrant catalog integration

RADAR pins the `aberrant` release in
`backend/services/radar/pyproject.toml`. Shared configuration, the API, and TACTIC
read `off_key_core/models/adaptive_catalog.json`; they do not import NumPy,
SciPy, or Aberrant. The snapshot is generated from the same installed
library as RADAR. `models/adaptive.py` owns only the
supported-model policy, application defaults and resource limits. Constructor schemas and default capability descriptions come
from Aberrant. Algorithm family is separate from Offkey's `adaptive_aberrant`
routing family. `off_key_core/models/calibration_catalog.json` is the same kind
of snapshot for the calibration methods of `aberrant.calibration`, written and
checked by the same command.

After changing the dependency pin or model policy, regenerate and verify:

```bash
uv sync --project backend --all-packages --all-groups --frozen
uv run --project backend python -m off_key_radar.catalog --write
uv run --project backend python -m off_key_radar.catalog --check
```

CI compares the snapshot with the installed runtime, and RADAR's Docker build
runs the same check. The image leaves out matplotlib, which PyOD needs only for
plotting and for detectors RADAR does not offer, so the build then imports every
RADAR module and offered component and fails if one needs it. API responses expose `catalog_id`, `algorithm_family`,
`available`, and `default_capabilities`. These capabilities describe application
**defaults**, not arbitrary edited parameters. Shared request validation checks
schemas, sensor cardinality, resource budgets, and preprocessing policy. RADAR
resolves actual capabilities, checks model/PCA warm-up, and executes constructor
validation at startup. Models needing observer-, bucket-, or graph-based
readiness cannot be added by simply editing the allowlist.

`AdaptiveStreamConfig.detector_mapping()` produces the versioned Aberrant
configuration, with a feature-schema guard first. Pipeline monitors build the
same configuration in `pipelines/adapters.py` (see
[Monitoring pipelines](monitoring-pipelines.md)); both fill the detector's
feature-bound parameters (`abs_diff`, `key`, `keys`) through
`bind_detector_parameters` in `off_key_core.models.adaptive`. RADAR constructs the pipeline
through `DetectorConfig`, then applies Offkey's explicit unit-interval input
policy where required. Checkpoints contain the normalized configuration,
configuration fingerprint, input keys, package version, and lifecycle state.
Signed atomic checkpoint I/O remains owned by Offkey. Runtime model information
includes the resolved model identity and capabilities.

Integrated production releases seed the tested RADAR image on backend nodes, stop
active workers and restart the same monitors, with the same ids, runs and
checkpoints, from their saved configurations compiled by the release. The
production workflow verifies them before completing the release. A checkpoint
records the model runtime it was written by: Python and the scientific
dependencies to their minor version, and Aberrant and nonconform exactly. A worker
whose runtime or configuration differs sets the checkpoint aside and calibrates
again under the same id, and its run timeline says why.
Validate the image and the opt-in `test_adaptive_lane_e2e.py` flow against a
non-production MQTT/PostgreSQL stack before deploying.

## Related pages

- [Data model](../reference/data-model.md)
- [Backend API](../reference/backend-api.md)
- [Environment variables](../reference/environment-variables.md)
- [Testing and debugging](testing-debugging.md)
