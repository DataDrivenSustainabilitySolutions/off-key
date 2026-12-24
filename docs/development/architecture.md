# Architecture

Service boundaries, end-to-end execution flows, startup readiness and cross-package contracts. Read [How it works](../how-it-works.md) first for a high-level introduction.

## Runtime topology

Aberration runs as four primary containers (plus optional model inference and local development fixtures) coordinated through a single PostgreSQL + TimescaleDB database:

- **`frontend`** (React + Nginx / Vite): serves the single-page web application and proxies `/api` to `core`.
- **`core`** (`aberration-core`, FastAPI): modular Python runtime supporting `--role all | api | control | ingest | migrate`. By default (`--role all`), it initializes or verifies the database schema, serves the `/v1` HTTP API and `/v1/mcp` MCP server, runs the hosted chat assistant and Linux-namespaced component build/replay sandbox (`aberration-host`), reconciles monitor lifecycles, and runs direct MQTT/HTTP collection plus push ingestion. Worker-only instances (`--role control,ingest`) expose only `/health`, `/ready` and `/ready/schema`.
- **`mqtt-radar`** (`off_key_radar.pool`): the RADAR worker pool. Each replica leases monitor rows from `radar_workloads` and supervises one child process per monitor, streaming aligned telemetry ticks through `aberration-host` (Wasmtime).
- **`forecast`** (`off-key-forecast`): internal HTTP model inference service hosting pretrained forecasting checkpoints (Timestral) and multivariate window scorers (`pca-reconstruction`, `mahalanobis-distance`). Opt-in locally (`--profile forecast`); deployed on the internal app network in production. See [Forecast service](../operations/forecast-service.md).
- **`timescaledb`** (PostgreSQL 15 + TimescaleDB): relational state, encrypted source credentials, WebAssembly component artifacts, Dojo datasets, hypertables (`telemetry`, `monitoring_evidence`, `anomalies`) and continuous aggregates (`telemetry_1m`, `telemetry_1h`).
- **`database-roles`** (one-shot startup job): runs as the PostgreSQL superuser before `core` to provision least-privilege `aberration_core` (schema owner, non-superuser) and `aberration_radar` (row-level read/write only; no access to user credentials, sessions, agent keys or source secrets) logins.
- **Local-only fixtures:** `source-broker` (Mosquitto), `broker-route` (SOCKS5 proxy) and `mailpit` (SMTP capture).

## Service ownership matrix

| Component | Owns | Reads from | Writes to | Hard dependencies |
| --- | --- | --- | --- | --- |
| `frontend` | Browser routing, canvas authoring, local Wasm replay worker, ECharts views | Core `/v1` API (via `/api`) | Browser storage & `/v1` mutations | `core` |
| `core` (`api`) | Auth, RBAC, catalogue CRUD, push ingest (`/v1/ingest*`), MCP tools (`/v1/mcp`), hosted assistant, sandboxed component builds & replays | Database, `aberration-host`, `forecast` | Relational tables, `telemetry`, `library_components`, `design_*` | `timescaledb` |
| `core` (`control`) | Monitor workload reconciliation (`TACTIC`), silence/alert notification batching | `services`, `radar_workloads`, `alarm_notifications` | `radar_workloads`, SMTP alert emails | `timescaledb`, SMTP (when enabled) |
| `core` (`ingest`) | Direct MQTT subscriptions and HTTP polling (`SystemCollector`) | `system_configuration`, `source_credentials`, upstream brokers & APIs | `telemetry` (`log_seq`), `collection_state` | `timescaledb` |
| `mqtt-radar` | Streaming monitor execution, silence detection, signed runtime checkpoints | `radar_workloads`, `telemetry` (`log_seq`), `library_components`, `forecast` | `monitoring_evidence`, `anomalies`, `radar_runtime_checkpoints` | `timescaledb` |

## End-to-end flows

### 1. Authentication and authorization

1. Members sign in via `POST /v1/auth/login`, receiving a short-lived JWT access token in page memory and an `HttpOnly` refresh cookie (`12h`, or `30d` with `remember_me` and daily secret rotation).
2. Protected routes verify active membership and role permissions on every request.
3. Agent keys (`offkey_*`, excluding `offkey_ingest_*`) bypass member roles and can call only endpoints explicitly decorated with `OPEN_TO_AGENTS` or `STARTS_SERVICES` (`x-agent-access` in OpenAPI, enforced by `test_access_matrix.py`).
4. Source-scoped push tokens (`offkey_ingest_*`) are accepted exclusively by `POST /v1/ingest` and `POST /v1/ingest/otlp`.

### 2. Telemetry ingestion

1. Members with `manage_sources` save broker/API/push definitions and explicitly apply recording policies (`Off`, `Every message`, `At intervals`).
2. `SystemCollector` (fenced by PostgreSQL advisory lock `SYSTEM_INGRESS_LOCK`) maintains QoS 1 MQTT subscriptions and keep-alive HTTP `GET` pollers, decoding JSON Pointer fields and deduplicating `timestamp_pointer` observations. Push clients post JSON, NDJSON or OTLP metric batches directly to `/v1/ingest*`.
3. Every database write acquires a commit-order lock so `telemetry.log_seq` becomes visible monotonically alongside `collection_state` updates in the same transaction. Push requests return `200 OK` strictly after database commit (or `503` with `Retry-After` under backpressure).

See [Catalogue and collection](../operations/system-collection.md) for reconnect, deduplication and throughput behavior.

### 3. Monitor lifecycle and RADAR leasing

1. Submitting `POST /v1/monitors/component-graph` validates every pinned component digest in the `aberration.graph/1` graph against built-in releases (`components/release/`), host-backed built-ins and approved `library_components` rows (`tested`+ for shadow; `live`-reviewed for live).
2. For live monitors, the transaction atomically claims the bound readings so two live monitors cannot claim the same reading; shadow monitors share readings freely.
3. `core` persists the `services` row (`desired_state = running`), `monitor_records` audit entry and `radar_workloads` row (`desired = run`) pinned to `TACTIC_RADAR_IMAGE`.
4. A `mqtt-radar` pool replica matching that runtime claims the row with `FOR UPDATE SKIP LOCKED`, spawns `python -m off_key_radar` as a child process, passes `MonitorLaunch` JSON over stdin, and renews leases on every poll (killing children via a watchdog if renewal stalls for half the lease window).
5. Stopping or deleting sets `desired = stop` and waits until the pool confirms child termination before releasing exclusive reading claims and cleaning up the workload row.

### 4. Streaming detection, evidence and recovery

1. Each monitor child polls `telemetry` for its bound `reading_id`s where `log_seq > checkpoint.log_position`, reorders slightly out-of-order event timestamps, and aligns readings into ticks (`MessageProcessor` + `SensorStateCache`).
2. `ComponentGraphRunner` streams aligned ticks to a persistent `aberration-host stream` subprocess (Wasmtime), servicing any `remote-forecast` or `remote-inference` calls over stdio JSON-RPC to `forecast`.
3. Unwired terminal `event`/`alarm` ports determine whether the tick fired (muted into `muted = true, alarm = false` when `shadow = true`); sideband forecasts and per-sensor attributions are attached to `monitoring_evidence`, and live alarms write `anomalies` + `alarm_notifications`.
4. At phase changes, regular intervals and graceful shutdown, RADAR asks `aberration-host` for a `snapshot` keyframe of all node instances and commits an HMAC-SHA256-signed, signature-fenced checkpoint in `radar_runtime_checkpoints`.

See [Monitoring pipelines](monitoring-pipelines.md), [RADAR capacity](../operations/radar-capacity.md) and [RADAR recovery](../operations/radar-recovery.md).

## WebAssembly components and generated contracts

### Component artifacts

Built-in Rust components (`components/builtin/*`) compile to `wasm32-unknown-unknown` WebAssembly components against `components/wit/component.wit` (`aberration:component@0.1.0`). Both `core` and `mqtt-radar` Docker images bundle `components/release/*.wasm` and the `aberration-host` binary; `components/fixtures/composer.py` transpiles the same components with `jco` into `frontend/src/features/composer/builds/` so browser replays match server Wasmtime execution bit-for-bit. CI runs `python3 components/fixtures/composer.py --check` to reject stale binaries.

### OpenAPI types and SDK generation

`backend/scripts/generate_pipeline_types.py` builds the gateway's OpenAPI document in memory, fails if any `2xx` route lacks a typed `response_model`, and generates:

- `frontend/src/types/pipelines.generated.ts`, `dojo.generated.ts` and `api.generated.ts`
- `backend/libs/sdk/src/aberration/api.py` (Python SDK)
- `backend/libs/sdk/typescript/aberration.ts` (TypeScript SDK)

`make check` and CI run `generate_pipeline_types.py --check` on every pull request.

## Startup order and readiness probes

In local Compose, `depends_on` health checks start `timescaledb` → `database-roles` → `core` (`/ready`) → `frontend` and `mqtt-radar`. Production Swarm does not order container startup; instead, `core` starts with `--schema verify` after the release playbook runs migrations behind its maintenance fence, and `infra/scripts/check_application.py` gates release completion.

| Probe on `core` | Meaning |
| --- | --- |
| `GET /health` | Process liveness (stays `200` during transient database outages so Swarm does not restart loop `core`). |
| `GET /ready/schema` | Database schema bootstrap or verification succeeded. |
| `GET /ready` | Schema, database connectivity, control loops and direct collector writer are all healthy (`503` with `problems` list otherwise). |

## Failure triage

| Symptom | Likely fault boundary | First checks |
| --- | --- | --- |
| Web app loads without data | Proxy target or `core` ↔ `timescaledb` path | `core` `/ready`, `API_PROXY_TARGET`, `core` and `timescaledb` logs |
| Monitor start fails or stays `pending` | Component stage gate, reading claim conflict, or mismatched `RADAR_POOL_RUNTIME` | Response `detail`, active live monitors, `core` and `mqtt-radar` logs |
| Telemetry missing on recorded reading | Upstream network/auth, JSON Pointer mismatch, or collector write error | **Sources** connection diagnosis, **Settings → System status**, `core` logs |
| Evidence stops advancing | Stale input readings, `waiting_for_model` on `forecast`, or RADAR child crash | Monitor **Overview** status, `mqtt-radar` and `forecast` logs |
| Auth or alert emails missing | `EMAIL_NOTIFICATIONS_ENABLED=false` or SMTP transport failure | Mailpit locally (`:8025` / `:8026`) or `EMAIL_*` / `SMTP_*` settings in `core` logs |

## Related pages

- [Monitoring pipelines](monitoring-pipelines.md)
- [Data model](../reference/data-model.md)
- [Backend API](../reference/backend-api.md)
- [Environment variables](../reference/environment-variables.md)
- [Deployment modes](../operations/deployment-modes.md)
