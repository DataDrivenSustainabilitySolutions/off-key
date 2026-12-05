# How aberration works

aberration watches numeric telemetry from connected systems and tells people
when something behaves unusually. Members point it at their MQTT brokers or
HTTP APIs, choose readings to record, design a detection pipeline for them and
start it as a monitor. The monitor scores every new observation, raises an alarm
when the score is surprising enough, and stores the evidence behind each
decision so a person can check it.

This page explains the whole application at the level you need to make design
decisions and to explain it to someone else. Each section goes one level
deeper; stop when you know enough. Detailed pages are linked at the end of each
section.

## In one picture

```mermaid
flowchart LR
  members(["Members<br/>web app"])
  agents(["Agents<br/>API key, MCP"])
  app["<b>aberration</b><br/>record · detect · explain"]
  sources[("Your sources<br/>MQTT brokers, HTTP APIs")]

  members -- "design, start, review" --> app
  agents -- "read, test, propose" --> app
  app -- "subscribe or poll" --> sources
```

| Who | What they do |
| --- | --- |
| **Members** | Sign in with email and password. Describe sources, choose what to record, design and start monitors, review alarms. What each member may change depends on their role. |
| **Agents** | Programs that sign in with a key, through the same API or its MCP server. They read data, test designs offline and propose or start monitors within the limits of their key. |
| **Sources** | The systems being watched. aberration only reads from them: it subscribes to MQTT topics or polls HTTP paths with `GET`. It sends nothing back. |

Alarms are shown in the app and through the API. aberration sends no
notifications to other systems.

## Words used on this page

| Word | Meaning |
| --- | --- |
| **Source** | A broker entry: an MQTT broker or an HTTP API, with its entities (devices), topics or paths, and payload fields. |
| **Reading** | One numeric field of a source over time, such as a charger's voltage. |
| **Pipeline** (design) | A graph of steps, drawn in the composer, that turns readings into a score and a decision. |
| **Step** | One node of a pipeline: a transform, forecaster, detector, calibration or alarm policy. |
| **Monitor** | A pipeline running on live readings. Internally also called a RADAR service. |
| **Evidence** | What a monitor stores for each observation it scored: inputs, score, threshold, alarm. |
| **Alarm** | An observation the monitor's policy judged anomalous. Stored as an anomaly. |
| **Dojo** | Offline replay of a pipeline over recorded or imported data, to test it before it runs live. |

## The services

aberration is a set of Docker services around one PostgreSQL database. The
database is the hub: services coordinate by writing and reading rows, not by
calling each other.

```mermaid
flowchart TB
  browser(["Browser"]) --> frontend
  agent(["Agent"]) --> gateway
  sources[("Your sources<br/>MQTT, HTTP")]

  subgraph serve ["Serve people and agents"]
    frontend["frontend<br/>React app"] -- "/api → /v1" --> gateway["api-gateway<br/>the one HTTP API"]
  end

  subgraph ingest ["Record telemetry"]
    tactic["tactic-middleware<br/>background worker"] -- "raw envelopes" --> emqx{{"emqx-main<br/>internal broker"}}
    emqx --> proxy["mqtt-proxy<br/>collector"]
  end

  subgraph detect ["Detect"]
    radar["mqtt-radar<br/>one child per monitor"]
    dojo["dojo-worker<br/>offline replays"]
    forecast["forecast<br/>pretrained models"]
    radar -.-> forecast
    dojo -.-> forecast
  end

  db[("timescaledb<br/>PostgreSQL + TimescaleDB")]
  dbsync["db-sync<br/>schema"] --> db

  sources -- "subscribe / poll" --> tactic
  gateway -. "broker checks, live previews" .-> sources
  gateway <--> db
  tactic <--> db
  proxy -- "telemetry log" --> db
  radar <--> db
  dojo <--> db
```

| Service | Role | Scales by |
| --- | --- | --- |
| `frontend` | The React web app. Calls the API through `/api` on its own origin. | One replica |
| `api-gateway` | The only HTTP API, under `/v1`, plus an MCP server at `/v1/mcp` for agents. Checks who may do what, then runs the domain logic in process. Also checks brokers and opens short live previews. | One replica; stateless |
| `tactic-middleware` (TACTIC) | The background worker. Keeps subscriptions and polls to sources running, moves pipeline activations through their phases, and keeps monitor records in step with the RADAR pool. Serves only `/health` and `/ready`. | One replica |
| `emqx-main` | Internal MQTT broker. Carries only the raw envelopes from TACTIC to the collector. | One node, optional cluster |
| `mqtt-proxy` | The collector. Applies the collection policy (which readings, how often), parses values and appends them to the telemetry log. | One replica |
| `mqtt-radar` (RADAR pool) | Runs monitors. Each replica leases monitor rows from the database and runs each as a child process. | More replicas, more monitors |
| `dojo-worker` | Replays queued Dojo runs, one per replica. Same image as RADAR, so offline and live results match. | More replicas, more parallel runs |
| `forecast` | Serves pretrained forecasting models to forecaster steps, so model weights stay out of every worker. | Optional |
| `db-sync` | Creates the schema on a fresh database and reports schema readiness. | One replica |
| `timescaledb` | All state: configuration, telemetry, evidence, alarms, workloads, Dojo data. | One node |

Two things to keep in mind:

- **TACTIC and the API share code.** The API package depends on the TACTIC
  package and calls its domain services directly. TACTIC is "the API's
  background half", not a service the API calls over HTTP.
- **Nothing starts containers at runtime.** A monitor is a row in
  `radar_workloads`, not a container. Adding capacity means adding RADAR
  replicas.

See [Architecture](development/architecture.md) for each service's contracts,
startup order and failure modes.

## From a source to an alarm

This is the main data path. Once the collector commits a reading to the
telemetry log, it is durable: monitors and the Dojo read it from there and can
restart without losing it. Before that commit, TACTIC and the collector hold
readings in bounded memory queues, so a crash there can lose the readings still
queued.

```mermaid
sequenceDiagram
  autonumber
  participant S as Source
  participant T as TACTIC
  participant E as Internal EMQX
  participant P as Collector
  participant DB as Database
  participant R as Monitor (RADAR)
  participant UI as Web app

  T->>S: subscribe to topics / poll paths
  S-->>T: payload
  T->>E: raw envelope
  E->>P: raw envelope
  P->>P: apply collection policy, parse fields
  P->>DB: append to telemetry log (log_seq)
  R->>DB: read rows after its last log_seq
  R->>R: run the pipeline: score, calibrate, decide
  R->>DB: evidence, alarm, checkpoint (one transaction)
  UI->>DB: poll history, evidence, alarms (through the API)
```

| Stage | What happens | Why it is built this way |
| --- | --- | --- |
| **Describe** | A member saves brokers, entities, topics and payload fields in **Sources**. The catalogue is one versioned document. | One authoritative definition, export and import as a file. |
| **Select** | Recording is switched on per reading. Saving a definition alone records nothing. | Cost and privacy stay under explicit control. |
| **Ingest** | TACTIC subscribes or polls and forwards everything as envelopes through the internal broker. MQTT and HTTP look the same from here on. | One path for every protocol; the collector never talks to outside networks. |
| **Collect** | The collector keeps only selected readings, samples them and appends them to `telemetry`. Each row gets a `log_seq`, assigned in commit order. | A strict order that readers can resume from. |
| **Detect** | Each monitor reads its readings from the log by `log_seq`, in order, and saves its position with its checkpoint. A slow or restarted monitor catches up; nothing is dropped. | Replay and live use the same code and the same clock rules. |
| **Explain** | Every scored observation becomes a `monitoring_evidence` row; an alarm also becomes an `anomalies` row. Charts draw both. | Every alarm can be traced to the numbers that caused it. |

Telemetry, evidence and alarms are TimescaleDB hypertables with a retention
window. Long chart ranges read per-minute and per-hour aggregates.

See [Catalogue and collection](operations/system-collection.md) and
[Data model](reference/data-model.md).

## Inside a monitor

A pipeline is a graph of steps. Data flows left to right, one observation at a
time.

```mermaid
flowchart LR
  in["<b>Input</b><br/>aligned readings"] --> prep["<b>Prepare</b><br/>smooth, lag, despike,<br/>formula, gate"]
  prep --> tr["<b>Transform</b><br/>scale, PCA, select,<br/>merge, expected value"]
  tr --> det["<b>Detect</b><br/>detector or rule:<br/>one score"]
  tr --> fc["<b>Forecast</b><br/>expected value<br/>and band"]
  fc --> det
  det --> cal["<b>Calibrate</b><br/>score → how surprising<br/>(p-value, rank)"]
  cal --> pol["<b>Decide</b><br/>alarm policy:<br/>quantile, martingale,<br/>CUSUM, Shiryaev-Roberts"]
  pol --> out["<b>Output</b><br/>evidence + alarm"]
```

| Part | Role |
| --- | --- |
| **Input** | Joins the chosen readings into one observation, using each reading's latest value until it goes stale. |
| **Prepare** | Deterministic steps that run once per observation before anything learns. |
| **Transform** | Learned or fixed steps that reshape features. Scalers and PCA learn from data. |
| **Detect** | Produces a score. Detectors come from the [aberrant](https://github.com/OliverHennhoefer/aberrant) library, PyOD, or a rule that uses a feature as its score. Several detectors can be combined by rank. |
| **Calibrate** | Turns raw scores into a common scale by comparing them with scores seen during calibration, so thresholds mean the same for every detector. |
| **Decide** | The alarm policy: a simple quantile threshold or a sequential test that accumulates evidence over time. |

Every pipeline learns in one of two ways:

| Strategy | How it learns | Good for |
| --- | --- | --- |
| **Static baseline** | Collects a training window, fits once, collects a calibration window, then freezes and monitors. | Stable systems with a known normal period. |
| **Adaptive stream** | Learns online from every observation, scores before it learns, and keeps adapting. | Systems that drift slowly. |

A running monitor reports its stage: `starting`, `waiting_for_data`,
`collecting_training`, `collecting_calibration`, `training`, `operational`,
and `degraded`, `failed` or `stopped` at the end.

**Who owns what.** aberrant owns the numerics (detectors, online transforms,
the graph executor). aberration compiles designs into aberrant's API and owns
everything around it: bindings to readings, lifecycle, calibration, alarm
policy, persistence and presentation. The control plane (API, TACTIC, core
models) never imports a numeric library. It reads a generated snapshot of
aberrant's catalogue instead, so only RADAR and the Dojo worker carry NumPy,
SciPy and aberrant.

See [Monitoring pipelines](development/monitoring-pipelines.md) and
[Monitoring](user-guide/monitoring.md).

## Lifecycles

Three state machines carry most of the behavior. All three live in database
rows, so any process can pick up where another stopped.

### Starting or replacing a monitor

Every start, whether from a form, the composer or an agent, is a **pipeline
activation**. The API records it; TACTIC moves it forward.

```mermaid
stateDiagram-v2
  [*] --> requested
  requested --> preflighting: build the pipeline in the exact RADAR image
  preflighting --> validated
  validated --> retiring: stop the monitor it replaces
  retiring --> starting
  starting --> awaiting_heartbeat: monitor row written
  awaiting_heartbeat --> succeeded: first healthy heartbeat
  succeeded --> [*]
  state "any open phase" as open
  open --> cancelling: cancelled or failed
  cancelling --> cancelled: cleanup confirmed
  cancelling --> failed: cleanup confirmed
```

The readings a monitor uses are claimed before any remote work, so two monitors
never hold the same reading. Claims stay until a stop is confirmed, and
cancelling before the old monitor is retired leaves it running. The preflight is itself a one-off RADAR workload: it proves the
design builds in the runtime that will run it.

### Running a monitor in the RADAR pool

A `radar_workloads` row has two columns that matter: `desired` (what the
control plane wants: `run` or `stop`) and `state` (what the pool reports).

```mermaid
stateDiagram-v2
  direction LR
  [*] --> pending: row written (desired = run)
  pending --> running: a replica leases it
  running --> pending: crash or lease expired
  running --> shutdown: desired = stop, child ended
  running --> complete: one-off job ended
  running --> failed: one-off job failed
  shutdown --> [*]: row removed
```

A replica renews its leases on every poll. If it cannot renew for half a lease,
it kills its children, so a monitor never runs twice. Monitors also fence their
own checkpoint writes. A crashed monitor resumes from its last signed checkpoint
and its saved `log_seq`.

### Replaying in the Dojo

A Dojo run goes `queued → running → succeeded`, or ends `failed` or
`cancelled`. Workers claim runs with `FOR UPDATE SKIP LOCKED`; a run whose
worker stops sending heartbeats is failed by the next worker that polls.

See [Dojo as a testbed](development/dojo.md) and
[RADAR recovery](operations/radar-recovery.md).

## Who may do what

| Actor | Signs in with | May |
| --- | --- | --- |
| **Member** | Email and password, bearer token | Read everything. Changes need a permission from their role: `manage_sources`, `manage_monitors`, `manage_alarms`, `use_dojo`, `manage_members`. |
| **Administrator** | Same | Every permission, always, including ones added later. |
| **Agent** | A key (`offkey_…`), over the API or MCP | Read, test designs in the Dojo, propose designs. Starts depend on the key: `nothing` (propose only), `shadow` (alarms recorded but muted) or `live`. May stop only a shadow monitor its own key started, with a note. Cannot stop live or other monitors, replace or delete monitors, or change sources, members, roles or keys. |

New routes are closed to agent keys until someone opens them on purpose.

See [Single organization](single-organization.md).

## How the code is organized

The repository follows the service split. Shared rules live in one place, and
lint, type checks and tests enforce the boundaries.

```mermaid
flowchart TB
  subgraph backend ["backend/ (Python, uv workspace)"]
    core["libs/core: off_key_core<br/>DB models, Pydantic schemas,<br/>pipeline compiler, auth, config"]
    gw["services/api/gateway"] --> tac["services/middleware/tactic<br/>domain services"]
    gw --> core
    tac --> core
    proxy["services/mqtt/proxy"] --> core
    radar["services/mqtt/radar<br/>RADAR + Dojo worker"] --> core
    radar --> aberrant[["aberrant"]]
    sync["services/db/sync"] --> core
    fc["services/forecast/service"]
  end
  subgraph fe ["frontend/src (React, TypeScript)"]
    direction LR
    app --> pages --> features["features/*"] --> domain --> shared
  end
  core -. "generated TypeScript types" .-> fe
```

| Rule | Enforced by |
| --- | --- |
| Pipeline and Dojo schemas are defined once, as Pydantic models in `off_key_core`. Frontend types and the design-file JSON Schema are generated from them. | `make check` fails while generated files are stale. |
| A fresh database is built from the ORM models; only existing databases run migrations. | `db-sync` and the release workflow |
| Frontend folders may only import downward: `app → pages → features → domain → shared`. | ESLint (`frontend/eslint-layers.js`) |
| The control plane imports no numeric library. | RADAR catalogue snapshot check |

See [Developer setup](development/setup.md) and
[Contributing and CI](development/contributing-ci.md).

## How it is deployed

| | Local | Production |
| --- | --- | --- |
| Started with | `docker compose up -d --build` or `make local-up` | GitHub Actions, then Ansible over a private network |
| Orchestration | Docker Compose, with start order from health checks | Docker Swarm, with backend and frontend nodes |
| Ingress | `localhost:5173` | Cloudflare tunnel → Traefik |
| Sources | Fixture brokers (`source-broker`) | Members' own brokers and APIs |
| Email | Mailpit | SMTP provider |
| Logs | Container logs | Alloy → Loki → Grafana |

A production release deploys the exact images CI tested. It pauses monitor
changes, applies pending migrations with writers stopped, then restarts every
active monitor from its saved configuration with fresh calibration.

See [Deployment modes](operations/deployment-modes.md) and
[Production releases](operations/production.md).

## Design principles

These choices shape the system. Keep them in mind when you change it, or change
them on purpose.

| Principle | In practice |
| --- | --- |
| **The database is the coordinator.** | Intent, leases, heartbeats and positions are rows. Services restart freely and pick up from the database. |
| **Write intent first, then act.** | Activations, stops and catalogue changes are stored before any remote work, and resumed after a crash. |
| **One owner per concern.** | TACTIC talks to sources, the collector writes telemetry, RADAR writes evidence, the API serves people. |
| **Replay equals live.** | Monitors and the Dojo read the same stored data with the same code and clock rules, so a test in the Dojo predicts live behavior. |
| **Every alarm is explainable.** | Evidence stores what each detector saw and scored, and why the policy alarmed. |
| **Schemas are defined once.** | Pydantic models in core generate the browser types and the design-file schema. |
| **Clean breaks over compatibility.** | No shims or old code paths for now; a release restarts monitors fresh. |

## Where to read next

| If you want to… | Read |
| --- | --- |
| Run it locally | [Getting started](getting-started.md), [Local deployment](development/local-deployment.md) |
| Use the app | [Web app](user-guide/web-app.md), [Monitoring](user-guide/monitoring.md) |
| Change a service | [Architecture](development/architecture.md), [Backend API](reference/backend-api.md) |
| Change detection | [Monitoring pipelines](development/monitoring-pipelines.md), [Design file](reference/design-file.md) |
| Test a design offline | [Dojo as a testbed](development/dojo.md) |
| Operate production | [Production releases](operations/production.md), [Recovery](operations/recovery.md) |
