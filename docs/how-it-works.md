# How it works

Aberration collects numeric telemetry from connected systems, runs streaming anomaly detection graphs on it, and records the evidence behind every alarm.

Members connect MQTT brokers, HTTP APIs or push endpoints, select readings to record, build or ask an agent to build a component graph, and start it as a live or shadow monitor. Each monitor scores incoming observations, raises alarms when terminal rules fire, and stores per-tick evidence so operators can inspect what happened.

## System overview

```mermaid
flowchart LR
  members(["Members<br/>web app"])
  agents(["Agents<br/>API key, MCP, SDK"])
  app["<b>aberration</b><br/>collect · detect · explain"]
  sources[("Your sources<br/>MQTT, HTTP, Push / OTLP")]

  members -- "configure, review, start" --> app
  agents -- "inspect, write, replay, start" --> app
  app -- "subscribe or poll" --> sources
  sources -- "push metrics" --> app
```

| Actor | Role |
| --- | --- |
| **Members** | Sign in with email and password. Configure sources and recording, build or review detection graphs, manage monitors and investigate alarms according to their role permissions. |
| **Agents** | Programs authenticating with an `offkey_` key over REST, MCP or the typed SDKs. They inspect readings, write and compile WebAssembly components, replay graphs on historical or fault-injected datasets, answer chats and start shadow or live monitors within their key's grant. |
| **Sources** | External systems supplying telemetry. Aberration subscribes to MQTT topics, polls HTTP endpoints with `GET` (sending nothing back), or accepts authenticated HTTP/OTLP metric pushes at `/v1/ingest*`. |

Alarms appear in **Reporting**, on reading charts and through the API, and are batched once per minute into alert emails for `ANOMALY_ALERT_RECIPIENTS`.

## Core terms

| Term | Meaning |
| --- | --- |
| **Source** | A catalogue connection entry (`mqtt`, `http` or `push`), together with its devices, topics/paths/metric names and payload fields. |
| **Reading** | One field of a source tracked over time, such as cooling circuit flow or phase current. Numeric readings store full time-series history and can be monitored. |
| **Component** | A typed stream-processing step (`transform`, `model`, `calibrator`, `rule` or `post-processing`), compiled from Rust to WebAssembly (`aberration:component@0.1.0`) or backed by the model inference service. |
| **Graph** | A directed acyclic pipeline (`aberration.graph/1`) wiring recorded readings through pinned component digests to event, score or alarm outputs. |
| **Monitor** | A pinned component graph running continuously on live readings inside the RADAR worker pool, in **live** or **shadow** mode. |
| **Evidence** | The record stored for every scored observation: aligned input timestamps, port outputs, score, threshold, forecast interval, sensor attributions and alarm state. |
| **Alarm** | An anomalous event raised by a live monitor (including reading-silence alarms) or recorded manually, persisted in `anomalies`. |
| **Designs (Dojo)** | The offline workspace for authoring component graphs, replaying them on recorded or fault-injected datasets, and curating frozen benchmark datasets. |

## Services

Aberration runs as a small set of Docker services coordinated through one PostgreSQL + TimescaleDB database. Services coordinate via database rows, leases and advisory locks rather than direct peer-to-peer RPC.

```mermaid
flowchart TB
  browser(["Browser"]) --> frontend
  agent(["Agent / Push client"]) --> core
  sources[("External MQTT & HTTP sources")]

  subgraph serve ["Serve, control & collect"]
    frontend["frontend<br/>React web app"] -- "/api → /v1" --> core["core (aberration-core)<br/>API/MCP, control, direct collector & sandbox"]
  end

  subgraph detect ["Detect & infer"]
    radar["mqtt-radar<br/>RADAR worker pool (Wasmtime)"]
    forecast["forecast<br/>pretrained & window models"]
    radar -.-> forecast
    core -.-> forecast
  end

  db[("timescaledb<br/>PostgreSQL + TimescaleDB")]

  sources -- "subscribe / poll / preview" --> core
  core <--> db
  radar <--> db
```

| Service | Responsibility | Scaling model |
| --- | --- | --- |
| `frontend` | Serves the React web app and proxies `/api` to `core`. | One replica |
| `core` (`aberration-core`) | Composable backend runtime (`--role all \| api \| control \| ingest \| migrate`). Serves the `/v1` HTTP API and `/v1/mcp` MCP endpoint, runs the hosted chat assistant and component build/replay sandbox, reconciles monitor lifecycles, and collects MQTT/HTTP/push telemetry directly into TimescaleDB. | One replica by default; roles can split across containers |
| `mqtt-radar` | RADAR worker pool. Each replica leases `radar_workloads` rows from the database and runs each monitor as an isolated child process executing `aberration-host`. | Horizontal: add replicas to run more monitors |
| `forecast` | Model inference service (`off-key-forecast`) serving pretrained forecasting checkpoints (Timestral) and multivariate sliding-window scorers so model weights stay out of worker images. | Optional locally; one replica (plus optional GPU worker) in production |
| `timescaledb` | Stores all durable state: catalogue, credentials, telemetry hypertables, evidence, alarms, component library, Dojo datasets, chats and workload leases. | Single primary node with WAL archiving |

Two structural properties shape operations:

- **One modular core with strict downward layers.** `aberration-core` composes `libs/gateway → libs/domain → libs/core` in one process by default, and can run individual roles from the same container image without code changes.
- **No runtime container spawning.** Starting a monitor inserts a row in `radar_workloads` rather than calling the Docker socket. Neither `core` nor `mqtt-radar` holds Docker API access.

See [Architecture](development/architecture.md) for startup order, probes and failure modes.

## From a source to an alarm

Once `core` commits an observation to the `telemetry` table, it is durable. Monitors read from the database log in commit order (`log_seq`), so a slow or restarted monitor resumes from its last checkpoint without dropping data.

```mermaid
sequenceDiagram
  autonumber
  participant S as Source
  participant C as Core (collector / push ingest)
  participant DB as TimescaleDB
  participant R as Monitor (RADAR + aberration-host)
  participant UI as Web app

  C->>S: subscribe to MQTT topics / poll HTTP paths (or receive POST /v1/ingest*)
  S-->>C: payload
  C->>C: apply recording policy, decode fields, deduplicate
  C->>DB: commit telemetry (log_seq) + collection_state atomically
  R->>DB: read rows after checkpointed log_seq
  R->>R: align readings, step component graph, compute evidence
  R->>DB: commit monitoring_evidence, anomalies & signed checkpoint
  UI->>DB: query history, evidence, attributions & alarms via API
```

| Stage | What happens | Why |
| --- | --- | --- |
| **Describe** | A member defines sources, devices, topics/paths and JSON Pointers in **Sources** (or uses live auto-discovery). The catalogue is stored as a revisioned document. | One auditable definition that exports and imports cleanly without embedding secrets. |
| **Select** | Recording is enabled explicitly per broker, topic or reading. Saving catalogue definitions alone starts no subscriptions. | Storage cost and upstream load stay under explicit operator control. |
| **Collect** | `SystemCollector` subscribes to MQTT topics or polls HTTP paths (while push clients `POST` to `/v1/ingest*`), samples or buffers readings, and commits `telemetry` and `collection_state` in one transaction with a monotonic `log_seq`. | Direct ingestion avoids an internal broker hop and gives monitors a gap-free commit cursor. |
| **Detect** | Each RADAR monitor reads its bound readings by `log_seq`, aligns timestamps, steps its pinned `aberration.graph/1` WebAssembly graph through `aberration-host`, and tracks silent inputs. | Live monitors and offline replays run the exact same binary components and alignment rules. |
| **Explain** | Every scored tick writes a `monitoring_evidence` row (including port outputs, forecast intervals and multivariate sensor attributions); live alarms also write `anomalies` and queue alert mail. | Every alarm traces back to the exact input timestamps, component outputs and sensor contributions that triggered it. |

Telemetry, evidence and alarms live in daily-chunked TimescaleDB hypertables with automatic compression and retention. Long chart ranges read `telemetry_1m` and `telemetry_1h` continuous aggregates. See [Catalogue and collection](operations/system-collection.md) and [Data model](reference/data-model.md).

## Inside a monitor

A monitor executes a pinned `aberration.graph/1` directed acyclic graph of components, one aligned tick at a time.

```mermaid
flowchart LR
  in["<b>Inputs</b><br/>1 reading (value)<br/>or N readings (features)"] --> tr["<b>Transforms</b><br/>smooth, clean,<br/>derive features"]
  tr --> mod["<b>Models</b><br/>Wasm detectors or<br/>host-backed forecasters / scorers"]
  mod --> cal["<b>Calibrators & Rules</b><br/>thresholds, z-score,<br/>CUSUM, p-values"]
  cal --> post["<b>Post-processing</b><br/>debounce, mute,<br/>alarm shaping"]
  post --> out["<b>Evidence & Alarms</b><br/>unwired terminal ports"]
```

- **Bit-identical WebAssembly components.** Built-in and custom components are written in Rust against `aberration:component@0.1.0` (`components/wit/component.wit`) and compiled to WebAssembly. Under Wasmtime (`aberration-host`), each instance has zero host imports (no clock, filesystem, network or ambient randomness), NaN canonicalization, a per-tick instruction fuel limit (10M instructions by default) and a 16 MiB memory cap. The same `.wasm` artifact runs in the browser via `jco` and on the server under Wasmtime with bit-identical outputs.
- **Host-backed remote models.** Heavy pretrained checkpoints (`timestral-forecaster@0.1.0`) and multivariate sliding-window models (`window-scorer@0.1.0`) run in the `forecast` service. `aberration-host` stays network-isolated (`unshare --net`) and requests batched predictions over a stdio JSON-RPC bridge managed by its parent Python process.
- **Typed ports and automatic broadcasting.** Ports carry `value`, `features`, `score`, `p-value`, `event` or `alarm`, and declare either `per-feature` or `joint` shape. Connecting an `N`-reading `features` input to a `per-feature` component runs `N` independent component instances in parallel lanes; `joint` components receive the full `N`-element vector together and can emit per-sensor attribution shares.
- **Promotion ladder.** Custom components are content-addressed by `sha256(name, source)` and move through `draft → tested → reviewed`. A passing replay on recorded telemetry promotes a `draft` to `tested`, which can run immediately in **shadow** monitors. Running in a **live** monitor requires an approved `live` review under the organization's promotion policy (four-eyes member approval, automated model review, or rule-based auto-approval).

See [Composer](user-guide/composer.md), [Components](user-guide/steps.md) and [Monitoring pipelines](development/monitoring-pipelines.md).

## Lifecycles

### Running a monitor in the RADAR pool

Live monitors hold an exclusive claim on their readings; shadow monitors share readings freely and record muted evidence without creating `anomalies` rows or sending alert emails.

Each active monitor has a row in `radar_workloads` with `desired` (`run` or `stop`) and `state`:

```mermaid
stateDiagram-v2
  direction LR
  [*] --> pending: row written (desired = run)
  pending --> running: replica leases row
  running --> pending: crash or lease expiry
  running --> shutdown: desired = stop, child exited
  shutdown --> [*]: row cleaned up
```

Replicas claim rows pinned to their runtime with `FOR UPDATE SKIP LOCKED` and renew leases on every poll. If a replica cannot renew within half the lease window, a watchdog kills its child processes so two replicas never run the same monitor simultaneously. Checkpoints in `radar_runtime_checkpoints` snapshot every component instance's state alongside the `log_seq` watermark and are HMAC-signed and ownership-fenced. See [RADAR capacity](operations/radar-capacity.md) and [RADAR recovery](operations/radar-recovery.md).

### Replaying graphs and components

Before starting a monitor, members and agents test components and full graphs offline:

- **In-browser replay** runs pure-WebAssembly graphs inside a browser Web Worker (`Replay in the browser`) with a 30-second budget and opens an interactive tick-by-tick scrubber.
- **Server replay** (`POST /v1/components/replay-graph` and `POST /v1/components/{id}/replays`) runs `aberration-host` inside an isolated Linux user/network/mount namespace (`unshare` + `chroot`), bridges host-backed model calls in batches, optionally injects labelled synthetic faults into a Dojo dataset copy, and scores precision, recall, detection delay and sensor attributions.

## Access boundaries

| Principal | Credential | Capabilities |
| --- | --- | --- |
| **Member** | Email + password (JWT + HttpOnly refresh cookie) | Read all shared workspace data (Dojo reads require `use_dojo`). Mutations require role permissions: `manage_sources`, `manage_monitors`, `manage_alarms`, `use_dojo`, `manage_members`. |
| **Administrator** | Email + password | Holds every current and future permission permanently. |
| **Agent** | `offkey_*` bearer key (REST, MCP or SDK) | Read devices, readings, profiles, alarms, evidence, monitors, datasets (excluding hidden holdout labels) and component library; write/compile/replay components and graphs; answer assigned chats; request reviews. Monitor startup depends on the key's `starts` setting (`nothing`, `shadow` or `live`). May stop only shadow monitors started by the same key, with a mandatory note. |
| **Push source** | `offkey_ingest_*` bearer token | Write metric batches for one specific `push` source to `POST /v1/ingest` and `POST /v1/ingest/otlp` only. |

New API routes reject agent keys by default (`403`) until explicitly marked `OPEN_TO_AGENTS` or `STARTS_SERVICES` and registered in the access-matrix contract test. See [Single organization](single-organization.md).

## Code organization

```mermaid
flowchart TB
  subgraph comp ["components/ (Rust, WebAssembly)"]
    wit["wit/component.wit<br/>aberration:component@0.1.0"]
    guest["guest/ + builtin/<br/>Rust SDK & built-in .wasm steps"] --> wit
    host["host/: aberration-host<br/>Wasmtime runner & graph engine"] --> wit
  end
  subgraph backend ["backend/ (Python, uv workspace)"]
    core["libs/core: off_key_core<br/>ORM models, Pydantic schemas, auth, config"]
    domain["libs/domain: off_key_domain<br/>collector, component sandbox, Dojo, orchestration"] --> core
    gw["libs/gateway: off_key_api_gateway<br/>/v1 HTTP API, /v1/mcp, hosted assistant"] --> domain
    gw --> core
    runtime["services/core: aberration_core<br/>CLI & --role composition"] --> gw
    radar["services/radar: off_key_radar<br/>RADAR pool & monitor runner"] --> core
    fc["services/forecast/service<br/>Timestral & window-scorer API"]
    sdk["libs/sdk<br/>generated Python & TypeScript clients"]
  end
  subgraph fe ["frontend/src (React, TypeScript)"]
    direction LR
    app --> pages --> features["features/*"] --> fdomain["domain"] --> shared
  end
  domain -. "invokes" .-> host
  radar -. "streams ticks" .-> host
  guest -. "jco browser builds" .-> fe
  gw -. "OpenAPI types & SDKs" .-> fe
  gw -. "OpenAPI types & SDKs" .-> sdk
```

| Invariant | Enforced by |
| --- | --- |
| API schemas are defined once in Pydantic; frontend TypeScript contracts and Python/TypeScript SDKs are generated from OpenAPI. | `generate_pipeline_types.py --check` in `make check` and CI |
| Built-in WebAssembly artifacts in `components/release/` and browser builds in `frontend/src/features/composer/` match the Rust sources byte-for-byte. | `components/fixtures/composer.py --check` |
| Backend packages only import downward (`aberration_core → off_key_api_gateway → off_key_domain → off_key_core`). | `test_architecture_boundaries.py` |
| Frontend modules only import downward (`app → pages → features → domain → shared`). | ESLint (`frontend/eslint-layers.js`) |
| Reference documentation covers every `.env.example` variable, database table and `/v1` route. | `test_reference_docs.py` and `test_env_contract.py` |

## Deployment modes

| Aspect | Local Compose | Self-hosted appliance | Production Swarm |
| --- | --- | --- | --- |
| Definition | `docker-compose.yml` + override | `compose.appliance.yml` | `infra/stack/docker-compose.swarm.yml` + overlays |
| Images | Built from local checkout | Published GHCR release tag | Exact CI-rehearsed image digests |
| Ingress | `localhost:5173` | `127.0.0.1:8080` (reverse-proxy ready) | Cloudflare Tunnel → Traefik |
| Email | Mailpit (`localhost:8025`) | Optional external SMTP | Authenticated SMTP (Resend) |
| Backups | Named Docker volume | Daily `pg_basebackup` sidecar (`./backups`) | Continuous WAL archive + encrypted off-host `restic` |

See [Deployment modes](operations/deployment-modes.md) and [Production releases](operations/production.md).

## Design principles

| Principle | In practice |
| --- | --- |
| **Database as coordinator** | Desired state, workload leases, heartbeats and log positions live in PostgreSQL rows so services can restart independently. |
| **Write intent before acting** | Monitor state changes, input claims and catalogue revisions commit before background workers act on them. |
| **Replay equals live** | Browser previews, server replays and live RADAR monitors execute the same compiled `.wasm` components with identical tick semantics. |
| **Sandboxed extensibility** | Agents can write new detection logic in Rust, but compilation runs offline inside unshared namespaces and execution runs in deterministic, import-free WebAssembly with fuel and memory caps. |
| **Explainable decisions** | Every scored observation retains its input timestamps, port outputs, forecast intervals and multivariate sensor attributions. |
| **Single source of truth for contracts** | Pydantic models, WIT definitions and SQL migrations each have one canonical home verified by CI checks. |

## Where to go next

| Goal | Pages |
| --- | --- |
| Run Aberration locally | [Getting started](getting-started.md), [Local deployment](development/local-deployment.md) |
| Connect sources and build monitors | [Sources](user-guide/sources.md), [Composer](user-guide/composer.md), [Components](user-guide/steps.md), [Monitors](user-guide/monitoring.md) |
| Work with AI agents | [Agents](user-guide/agents.md), [Dojo as a testbed](development/dojo.md) |
| Modify backend or components | [Developer setup](development/setup.md), [Architecture](development/architecture.md), [Monitoring pipelines](development/monitoring-pipelines.md) |
| Operate a deployment | [Deployment modes](operations/deployment-modes.md), [Production releases](operations/production.md), [Recovery](operations/recovery.md) |
