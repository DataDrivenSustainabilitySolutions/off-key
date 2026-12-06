# Architecture overview

This page describes the current production-oriented architecture in the repository.
For the big picture first, read [How aberration works](../how-it-works.md).

## When to use this page

Use this page to understand how services depend on one another, how data flows end to end, and where to triage failures.

## System shape

The platform runs as a Docker-based service mesh:

Visual monitor designs, numerical compilation, activation claims and recovery
contracts are described in [Monitoring pipelines](monitoring-pipelines.md).

- `frontend` (React): user-facing UI.
- `api-gateway` (FastAPI): the one API under `/v1`; it serves every request in
  process, with the domain services and the database.
- `tactic-middleware`: the background worker. It records sources, runs pipeline
  activations and keeps RADAR workloads in step; it serves only `/health` and `/ready`.
- `db-sync`: schema initialization and readiness API.
- `mqtt-proxy`: selected collection, sampling and accepted MQTT publishing.
- `mqtt-radar`: anomaly workload image; TACTIC launches one workload per monitor.
- `dojo-worker`: replays Dojo runs from the RADAR image; each replica runs one
  run at a time.
- `forecast`: pretrained forecasting models for forecaster steps; RADAR and Dojo
  workers ask it for forecasts. Opt-in locally (the `forecast` Compose profile);
  see [Forecast service](../operations/forecast-service.md).
- `timescaledb` (PostgreSQL + TimescaleDB): operational persistence.
- `emqx-main`, plus optional `emqx-worker`: internal broker.
- `source-broker`: deterministic local source telemetry broker.
- `mailpit`: local mail capture for authentication flows.

## Service responsibilities and interplay

| Service | Owns | Reads from | Writes to | Critical dependencies |
| --- | --- | --- | --- | --- |
| Frontend | User workflows and UI state | API Gateway `/v1` | Browser state | API Gateway, reached through `/api` on the frontend's own origin |
| API Gateway | The route contract, membership, catalogue, monitors, live views and broker checks | Database, brokers, model catalogue | Database, monitor stops and removals | Database |
| TACTIC worker | Source recording, pipeline activations and RADAR reconciliation | Database, brokers | Database, including RADAR workload rows | Database |
| DB Sync | Schema bootstrap and readiness | Database | Database schema | Database availability |
| MQTT Proxy | Selected admission, sampling and batching | Source-scoped raw EMQX topics | Numeric history (the telemetry log) and latest state | Catalog, internal EMQX and database |
| EMQX | Internal ingress bus | TACTIC's raw envelopes | The collector's subscriptions | Broker health and authentication settings |
| MQTT RADAR | Online anomaly detection | The telemetry log and workload rows | Monitoring evidence, anomalies and checkpoints | Database, model initialization |
| Dojo worker | Offline replay of queued Dojo runs | Dojo datasets and run configuration | Run status, progress and results | Database |
| TimescaleDB | Relational and time-series persistence | Write-capable services | Query results | Storage and schema readiness |

## End-to-end flows

### 1. Authentication and session flow

1. The frontend calls Gateway authentication routes under `/v1/auth`.
2. The API checks credentials against the database in the same process.
3. Password hashes and verification state are resolved through database-backed services.
4. Verification and reset emails use the configured SMTP service; local mode uses Mailpit.
5. The frontend stores the bearer token and attaches it to later API calls.

### 2. Telemetry ingestion flow

1. A member with `manage_sources` saves broker, entity, topic and payload-field definitions through Sources. A broker entry is an MQTT broker or an HTTP API with request paths in place of topics.
2. Collection is explicitly enabled for chosen readings; saving definitions alone does not select them.
3. TACTIC subscribes to selected upstream topics, or polls selected request paths with `GET`, using operator-provisioned networking and credentials. It forwards both as generation-scoped envelopes through internal EMQX, so every later step is the same for either protocol.
4. MQTT Proxy decodes admitted readings, applies collection policy and stores numeric history (the telemetry log) and latest state. It publishes nothing back to the broker.
5. RADAR reads each monitor's readings from the telemetry log by `log_seq`; a `telemetry/<entity>/<reading>` name identifies the stored stream. Gateway serves stored history and live monitoring evidence to the UI.

See [Collection](../operations/system-collection.md) for revision transitions and limits.

### 3. Monitoring lifecycle flow

1. An operator selects sensors and a strategy in the frontend.
2. The frontend calls Gateway monitor routes under `/v1/monitors`.
3. The API validates the request, persists the desired workload generation and
   claims its selected sensors before calling Docker. Pending and stopping
   monitors retain their sensor claims until reconciliation confirms the change.
4. TACTIC creates or adopts the deterministic `radar-<service-id>` workload.
   Reconciliation resumes interrupted creation requests and removes delayed
   creations whose intent was deleted, within the same database deployment scope.
5. A managed workload checks its persisted desired state and lifecycle version
   before starting its detector or subscribing. A delayed creation after stop or
   deletion exits without beginning monitoring. The admitted workload runs either
   the static-baseline or adaptive-stream lane.
6. Runtime state and processing stages are surfaced through the Gateway.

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
4. The frontend retrieves service state, evidence, counts, and events through the Gateway.

## Startup order and readiness

Local Compose starts everything with one command; its `depends_on` health
conditions form two chains:

- `timescaledb` → `db-sync` (`/ready/schema`) → `api-gateway` (`/health`) →
  `frontend`, with `tactic-middleware` (`/ready`) beside the API.
- `timescaledb`, `db-sync` and `emqx-main` → `mqtt-proxy` (`/ready` once the
  collection revision is applied).

Production Swarm has no start order; the release gates on
`infra/scripts/check_application.py` instead.

API liveness says nothing about the database; TACTIC readiness says its background services started.

## Service-to-service HTTP contracts

| Caller | Callee | Critical paths | Purpose |
| --- | --- | --- | --- |
| Frontend | API Gateway | `/v1/auth/*`, `/v1/catalogue*`, `/v1/devices*`, `/v1/readings/*`, `/v1/monitors/*`, `/v1/pipelines/*`, `/v1/pipeline-*`, `/v1/detectors`, `/v1/evidence*`, `/v1/alarms*` | Primary user contract |
| API Gateway (startup) | DB Sync | `/health` | Waits for the schema service before serving |
| Health tooling | API Gateway | `/health` | Gateway liveness |
| Health tooling | TACTIC | `/health`, `/ready` | Orchestration and registry readiness |
| Internal checks | DB Sync | `/health`, `/ready/schema` | Schema readiness |
| Internal checks | MQTT Proxy | `/health`, `/ready` | Collection readiness |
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
| Monitoring start fails | Model validation, sensor ownership, or no pool replica for the pinned image | TACTIC readiness and logs, `mqtt-radar` logs, `/v1/detectors`, active monitors |
| Telemetry is missing | Source, proxy parsing, or database write | Source publish, proxy logs/readiness, database health |
| Evidence is absent | RADAR workload or telemetry log | Service list, RADAR logs, recent telemetry rows |
| Authentication email is missing | SMTP configuration | Mail service logs and `EMAIL_*` transport settings |

## Deployment context

- **Local default:** `docker compose up -d --build` (loads `docker-compose.override.yml` for container names, ports, file sync and reload)
- **Cluster override:** `docker-compose.cluster.yml`
- **Swarm:** `infra/stack/docker-compose.swarm.yml`
- **Swarm ingress overlay:** add the integrated production ingress overlays

See [Deployment modes](../operations/deployment-modes.md) for operational commands.

## Aberrant catalog integration

RADAR pins the `aberrant` release in
`backend/services/mqtt/radar/pyproject.toml`. Shared configuration, Gateway, and TACTIC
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
uv run --project backend python -m off_key_mqtt_radar.catalog --write
uv run --project backend python -m off_key_mqtt_radar.catalog --check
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
active workers and restart their saved configurations under new UUIDs with fresh
calibration. The production workflow verifies them before completing the release.
Adaptive configuration carries its expected Aberrant version to reject mixed
versions. Cross-version model pickles are incompatible: preserve them for a
rollback, but allow the upgraded monitors to warm up and calibrate afresh.
Validate the image and the opt-in `test_adaptive_lane_e2e.py` flow against a
non-production MQTT/PostgreSQL stack before deploying.

## Related pages

- [Data model](../reference/data-model.md)
- [Backend API](../reference/backend-api.md)
- [Environment variables](../reference/environment-variables.md)
- [Testing and debugging](testing-debugging.md)
