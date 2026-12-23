# Environment variables

Every runtime setting of the tracked environment templates, by group.

## Configuration files

| File | Purpose | Commit policy |
| --- | --- | --- |
| `.env.example` | Tracked local-development template | Commit-safe placeholders only |
| `.env` | Local Compose and application configuration | Never commit |
| `infra/ansible/inventories/prod/group_vars/all/vault.yml.example` | Production secret names | Placeholders only |
| GitHub `production` environment | Encrypted vault, inventory and CI access | Private secrets |

Create the local files from the templates:

=== "Bash"

    ```bash
    cp .env.example .env
    ```

=== "PowerShell"

    ```powershell
    Copy-Item .env.example .env
    ```

!!! important
    Secret-bearing values are intentionally not reproduced in this documentation. Variable names and validation requirements are safe to document; runtime values belong in ignored files or a production secret store.

Production values are rendered by Ansible from the encrypted vault. See
[GitHub setup](../operations/github-setup.md) for secret names and access.

## Secret handling rules

Treat the values of these variables as secrets:

Services refuse to start while a secret still holds an example placeholder
(a value that still contains CHANGE_ME or REPLACE_ME, in any case or spelling).
`JWT_SECRET`, and `RADAR_CHECKPOINT_SECRET` in production, must also be at least
32 characters and look random. Generate each with `openssl rand -hex 32`.

| Variable | Requirement |
| --- | --- |
| `JWT_SECRET` | Unique signing secret, at least 32 characters; do not reuse between environments |
| `EMAIL_PASSWORD` | SMTP credential when authenticated delivery is enabled |
| `POSTGRES_PASSWORD` | Unique database credential outside disposable local development |
| `DEMO_VIEWER_PASSWORD` | Dedicated 32–72 byte server-only password; never use a real member's credential |

Generate secrets locally and put the output directly into the intended secret store or ignored environment file:

```bash
openssl rand -hex 32
```

Do not paste generated output into issues, logs, commits, screenshots, or documentation.

## Optional public demo

Use these only in a separate demo installation. See [Public demo](../operations/public-demo.md)
for deployment, administrator setup and source attribution.

| Variable | Default and meaning |
| --- | --- |
| `DEMO_MODE` | `false`; enables the gateway's explicit anonymous read allowlist |
| `DEMO_VIEWER_EMAIL` | Required in demo mode; identifies its dedicated viewer account |
| `DEMO_VIEWER_PASSWORD` | Required in demo mode; API and setup read `/run/secrets/DEMO_VIEWER_PASSWORD` in Swarm |
| `DEMO_GUEST_REQUESTS_PER_MINUTE` | `600`, from 10 to 6000; per-IP budget per gateway process |
| `DEMO_FEEDS_JSON` | Empty uses example asset selections; relay and initializer must use the same JSON |
| `DEMO_RELAY_HOST` | `demo-broker`; private destination broker, never a public provider |

## Application and HTTP

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `APP_NAME` | Required, no default; `.env.example` sets `aberration` | API title shown by the gateway; non-empty string |
| `ENVIRONMENT` | `development` | Runtime environment label |
| `DEBUG` | `false` | Debug-mode toggle; keep disabled in production |
| `BACKEND_PORT` | `8000` | Gateway host port |
| `FRONTEND_PORT` | `5173` | Frontend host port |
| `FRONTEND_BASE_URL` | `http://localhost:5173` | Base URL used in emailed links |
| `CORS_ALLOWED_ORIGINS` | Local frontend and Gateway origins | Valid JSON array of allowed origins |
| `PIPELINE_READS_PER_MINUTE` | `120` | Pipeline reads (designs, components, runs and monitor graphs) one member may make per minute before the API answers 429; at least 1 |
| `API_PROXY_TARGET` | `http://core:8000` | Development only: where the Vite dev server proxies `/api`; use `http://localhost:8000` for host-run Vite. The old name `VITE_API_URL` is still read. Built images always call `/api` on their own origin |

## Authentication

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `JWT_SECRET` | Not documented | Access-token signing secret |
| `ALGORITHM` | `HS256` | Must match the backend JWT implementation |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | Positive access-token lifetime |
| `SUPERUSER_MAIL` | Local placeholder address | Mailbox for the operator-generated first administrator invitation |

## Email

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `EMAIL_NOTIFICATIONS_ENABLED` | `true` (`false` in `compose.appliance.yml`) | Set `false` to boot without SMTP or alert recipients; when `true`, `SMTP_SERVER`, `EMAIL_FROM`, and valid `ANOMALY_ALERT_RECIPIENTS` are required |
| `EMAIL_USERNAME` | Local Mailpit user | SMTP username when credentials are enabled |
| `EMAIL_PASSWORD` | Not documented | SMTP password when credentials are enabled |
| `EMAIL_FROM` | Local placeholder address | Valid sender address |
| `SMTP_SERVER` | `mailpit` | Reachable SMTP host |
| `SMTP_PORT` | `1025` | SMTP port, `1–65535` |
| `MAIL_STARTTLS` | `false` | Enable STARTTLS when required by the provider |
| `MAIL_SSL_TLS` | `false` | Enable implicit TLS when required by the provider |
| `USE_CREDENTIALS` | `false` | Enables SMTP username/password authentication |
| `VALIDATE_CERTS` | `false` | Enable certificate validation outside local Mailpit use |
| `ANOMALY_ALERT_RECIPIENTS` | Local administrator address | Comma-separated addresses that get an email about new alarms, at most one a minute (optional when `EMAIL_NOTIFICATIONS_ENABLED=false`) |

## Hosted assistant

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | Empty | Anthropic API key the server uses to answer chats; empty means there is no hosted assistant and members connect an agent of their own. A secret: in production, put it in the secrets directory |
| `ASSISTANT_MODEL` | `claude-opus-5-5` | Model the hosted assistant runs |
| `ASSISTANT_EFFORT` | `high` | How hard it thinks: `low`, `medium`, `high`, `xhigh` or `max` |
| `ASSISTANT_MAX_STEPS` | `40` | Model turns one reply may take, each with its tool calls, before the assistant stops and says so |
| `ASSISTANT_RUN_MINUTES` | `20` | A reply that has not finished by then counts as stopped, for example by a restart, and the member may ask again |

## Component sandbox

The API builds and replays the components agents write. Without the three
paths it lists and reads the library and refuses to build.

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `COMPONENT_LIBRARY_DIR` | `components/release` | Trusted built-in Wasm files for monitor startup and replay. The core and RADAR images use `/usr/local/share/aberration/components`. Keep draft builds in a separate directory. |
| `COMPONENTS_DIR` | Unset | The repository's `components/`: the guest crate, the WIT contract, the template and `Cargo.lock` |
| `COMPONENT_BUILD_DIR` | Unset | A writable directory kept between builds, so a change to a draft rebuilds in under a second |
| `COMPONENT_HOST` | Unset | The `aberration-host` binary that describes and replays a component |
| `COMPONENT_BUILD_SECONDS` | `90` | How long one build may take before it is stopped |
| `COMPONENT_REPLAY_SECONDS` | `30` | How long one replay may take before it is stopped |
| `COMPONENT_REPLAY_TICKS` | `200000` | The most recent ticks a replay reads |
| `COMPONENT_BUILD_MEMORY_MB` | `3072` | The address space one build process may use |

A build and a replay run in new user, network, mount and process namespaces
(`unshare`), chrooted into a root that holds only `/usr`, the Rust toolchain,
the crates in `$CARGO_HOME/registry`, `COMPONENTS_DIR` and the build
directory. The server needs user namespaces; without them it builds nothing
and says why.

`components/Dockerfile` (build context `components/`) packages the pinned Rust
toolchain (`wasm32-unknown-unknown`), `wasm-tools` (`1.264.0`), `util-linux`
(`unshare`), the offline Cargo registry, `/components`, and the release
`aberration-host` binary at `/usr/local/bin/aberration-host`. When enabling
component builds in production, mount a persistent writable volume at
`COMPONENT_BUILD_DIR` (so warm rebuilds stay fast), ensure the container
runtime allows user and mount namespaces (no blocking seccomp/AppArmor rule),
and size the container memory limit above `COMPONENT_BUILD_MEMORY_MB`.

## PostgreSQL and TimescaleDB

Every backend service reads these with the same rules and no code defaults; the
defaults below come from `.env.example`. Monitors inherit them from the RADAR
pool; `RADAR_DATABASE_URL`, when set, replaces them for RADAR.

Each service logs in as its own role. The superuser in `.env`'s
`POSTGRES_USER` and `POSTGRES_PASSWORD` belongs to the database container and to
the `database-roles` job (`python -m off_key_core.db.roles apply`), which runs
before core and creates the other two:

- `aberration_core` owns the schema and applies migrations, but is not a
  superuser, so it cannot run server programs or read server files.
- `aberration_radar` (the RADAR pool, its monitors and the Dojo workers) reads
  and writes rows only. It cannot change the schema, and cannot read member
  logins, sessions, agent keys or source credentials.

The Compose files hand each service its login; in production Ansible derives
both passwords from the superuser password unless the vault sets
`core_database_password` or `radar_database_password`.

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `POSTGRES_USER` | `postgres` | Superuser in `.env`; each service gets its own role instead |
| `POSTGRES_PASSWORD` | Not documented | Database credential |
| `CORE_DATABASE_PASSWORD` | `local-development-core-password` | Password the `database-roles` job sets for `aberration_core` |
| `RADAR_DATABASE_PASSWORD` | `local-development-radar-password` | Password the `database-roles` job sets for `aberration_radar` |
| `POSTGRES_DB` | `off_key` | Database name |
| `POSTGRES_HOST` | `timescaledb` | Host reachable from backend containers |
| `POSTGRES_PORT` | `5432` | Database port, `1–65535` |

## Direct telemetry collection

Core's in-process `SystemCollector` (the `ingest` role) subscribes to configured external MQTT
brokers and polls HTTP sources directly, buffering measurements in memory and
committing `telemetry` and `collection_state` atomically to TimescaleDB.

Transient database failures are retained in bounded batches with backpressure
until persistence recovers. Recognized permanent record errors (PostgreSQL data
exceptions, NOT NULL/check violations, and oversized index rows) trigger
individual writes to isolate invalid records. Rejected records are logged as
`telemetry_writer.record_rejected`, counted in `total_records_rejected`, and
discarded; they are not stored for replay. Valid records continue through the
same transaction. Connection, schema, permission, foreign-key, and unknown
errors remain eligible for retry.

## RADAR worker pool and TACTIC-managed workloads

TACTIC writes each monitor and preflight job as a row of `radar_workloads`; replicas of the `mqtt-radar` pool lease the rows and run them as child processes. TACTIC has no Docker access.

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `RADAR_POOL_REPLICAS` | `1` | Pool replicas (Compose `deploy.replicas`); add replicas for more monitors |
| `RADAR_POOL_CAPACITY` | `8` | Children one replica runs at once, 1–256 |
| `RADAR_POOL_RUNTIME` | the `mqtt-radar` image | Set by Compose to the replica's own image; a replica claims only rows pinned to it, so it must equal `TACTIC_RADAR_IMAGE`. The appliance uses the fixed name `appliance`, so an upgrade keeps its monitors claimable |
| `TACTIC_RADAR_IMAGE` | `${MQTT_RADAR_IMAGE}` | The runtime TACTIC pins new monitors and preflight jobs to |
| `TACTIC_POOL_MEMORY_LIMIT` | `512m` | Memory one child may use before the pool kills it (reported as exit 137) |
| `TACTIC_POOL_RESTART_MONITORS` | `true` | Restart a crashed monitor child, within the crash budget |
| `TACTIC_RADAR_WORKLOAD_LIFECYCLE` | `ephemeral` | `ephemeral` or `persistent` |
| `TACTIC_PIPELINE_AUTHORING_ENABLED` | `true` | Enables creating and editing pipeline designs, publication and new activations in the visual workbench. Set `false` to place authoring in read-only mode while keeping existing graph execution, inspection, stopping and release recovery available. |
| `TACTIC_PIPELINE_PREFLIGHT_TIMEOUT_SECONDS` | `90` | Constructor preflight deadline, 5–300 seconds. Jobs run in the pool with a scrubbed environment: no broker or database credentials and no subscriptions. |
| `TACTIC_PIPELINE_HEARTBEAT_TIMEOUT_SECONDS` | `120` | Successor heartbeat deadline after creation, 10–600 seconds. |
| `TACTIC_PIPELINE_PHASE_TIMEOUT_SECONDS` | `900` | Longest an activation may stay in any other open phase before it ends as failed, 60–7200 seconds. |
| `TACTIC_PIPELINE_MAX_CONCURRENT_PREFLIGHTS`, `TACTIC_PIPELINE_MAX_CONCURRENT_TRANSITIONS` | `2`, `8` | Activation concurrency bounds; see [Monitoring pipelines](../development/monitoring-pipelines.md) |
| `TACTIC_RADAR_DEFAULT_MEMORY_LIMIT_MB`, `TACTIC_RADAR_DEFAULT_MAX_QUEUE_SIZE` | `384`, `256` | Managed worker budgets; see [RADAR deployment capacity](../operations/radar-capacity.md) |
| `TACTIC_RADAR_MAX_ACTIVE_MONITORS` | `20` | Monitor count limit; see [RADAR deployment capacity](../operations/radar-capacity.md) |
| `RADAR_CHECKPOINT_SECRET` | Development value in `.env.example`; a Swarm secret of the pool in production | Signs runtime checkpoints; monitor children inherit it from the pool. See [RADAR recovery](../operations/radar-recovery.md) |

## RADAR workloads

A monitor is configured by its launch, not by environment variables. TACTIC
writes a `MonitorLaunch` (`off_key_core.schemas.radar_launch`) into the
workload row: the monitor's identity and generation, its bound pipeline,
timing, shadow flag, silence limits and the `TACTIC_RADAR_DEFAULT_*` limits.
The pool hands it to the child on standard input, and the child validates it
with the same model. A preflight job gets a `PreflightLaunch` the same way. The
child's environment is the pool's own, so only these RADAR variables are read
from it:

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `RADAR_FATAL_PERSIST_RETRY_SECONDS` | `5` | Retry interval while a quarantined managed graph waits to persist its failed-run admission fence. Must be greater than zero and at most 30 seconds. No further graph calls or checkpoint exports occur. |

Monitors do not connect to a broker and read no broker, rate-limit or
payload-size settings.

## Forecast service

Host-backed model steps (`timestral-forecaster@0.1.0` and `window-scorer@0.1.0`)
ask the model inference service for forecasts and multivariate window scores;
see [Forecast service](../operations/forecast-service.md). Workers read the first
five variables; the service reads the rest. Core reads the URLs and tokens as
well, to list models, download weights, and run server replays.

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `FORECAST_API_URL` | empty (`http://forecast:8020` in production) | Where RADAR workers, preflight jobs, and core reach the CPU model inference service. Compose and Ansible set it on the RADAR pool, whose monitors and preflight jobs inherit it; core also falls back to `TACTIC_FORECAST_API_URL`. |
| `FORECAST_API_TOKEN` | unset; a Swarm secret in production | Bearer token shared by the service and its callers. Unset on both sides only on a development machine. |
| `FORECAST_API_TIMEOUT` | `10` | Seconds a worker waits for one answer, above 0 and at most 120. |
| `GPU_INFERENCE_API_URL` | empty | Optional second model inference worker (for example a CUDA node serving GPU models). When set, `InferenceRouter` merges `/v1/models` from both endpoints and routes each `model` ID to the worker that offers it. |
| `GPU_INFERENCE_API_TOKEN` | unset (falls back to `FORECAST_API_TOKEN`) | Optional bearer token for `GPU_INFERENCE_API_URL`; falls back to `FORECAST_API_TOKEN` when unset. |
| `FORECAST_API_HOST`, `FORECAST_API_PORT` | `0.0.0.0`, `8020` | Bind address and port of the service. |
| `FORECAST_CACHE_DIR` | `/models` | Where downloaded weights are kept; a volume in every deployment. |
| `FORECAST_TIMESTRAL_MODELS` | The four Timestral checkpoints | Comma-separated checkpoints the service offers. `repo@revision` pins one to a Hugging Face Hub commit, as production does. A step that names a checkpoint the service does not offer ends its run. |
| `FORECAST_TIMESTRAL_REVISION` | `main` | Hub branch, tag or commit for checkpoints named without their own revision. |
| `FORECAST_TORCH_THREADS` | `2` | CPU threads one forecast uses, 1–64. |
| `FORECAST_MAX_CONCURRENT_INFERENCES` | `2` | Maximum concurrent `/v1/forecast` and `/v1/infer` calls executed at once inside the worker (1–32), preventing CPU/GPU oversubscription under concurrent replays and monitors. |
| `FORECAST_NAIVE_SEASON_LENGTHS` | `1,24,96,144,168,288` | Season lengths of the built-in seasonal-naive baseline models. |
| `HF_TOKEN` | unset | Hugging Face token; only needed for checkpoints that are not public. |

## Internal services, retention, and logging

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `ABERRATION_ROLE` | `all` | Default role(s) for `aberration-core` when `--role` is omitted (`all`, `api`, `control`, `ingest`, `migrate`, or comma-separated server roles such as `control,ingest`) |
| `TELEMETRY_RETENTION_DAYS` | `14` | Retention for telemetry, monitoring evidence and anomalies; integer `1–365`. `aberration-core` reconciles existing policies during schema bootstrap; restart/redeploy `core` after changing this value. |
| `TELEMETRY_STORAGE_CAP_GB` | empty | Optional storage ceiling for telemetry and monitoring evidence, `0.1–100000` GB (decimal). Every 15 minutes, while over the cap, the oldest completed daily chunk is dropped, even if it is inside the retention window. Empty disables the cap. Restart/redeploy `core` after changing it. |
| `TELEMETRY_COMPRESS_AFTER_HOURS` | `24` | Age in hours (`24–8760`) after which TimescaleDB compresses completed `telemetry` chunks by `reading_id`. Raise this if monitors routinely replay outages longer than a day. Restart/redeploy `core` after changing it. |
| `METRICS_PORT` | empty | Port (`1024–65535`) on which `aberration-core` and the RADAR pool serve Prometheus metrics. Empty serves none. Production sets `9464` |
| `LOG_LEVEL` | `INFO` | Standard log-level token |
| `LOG_FORMAT` | `simple` | `simple` writes text lines that end with any `extra=` context as `key=value` pairs; `json` writes one object per line with that context under `extra` |
| `LOG_REDACT_PII` | `true` | Keep enabled where logs may contain user data |
| `LOG_PII_DEBUG_UNMASK` | `false` | Never enable in shared or production environments |
| `ENABLE_REQUEST_LOGGING` | `true` | HTTP request logging toggle (gateway only) |
| `ENABLE_PERFORMANCE_LOGGING` | `true` | Performance logging toggle (gateway only) |
| `LOG_CORRELATION_HEADER` | `X-Correlation-ID` | Request header that carries the correlation ID; the API echoes it in responses. Inbound IDs other than 1 to 128 letters, digits or `._:-` are replaced |

## Production images and collection ingress

Production resolves every application image to the digest published from the exact
tested main commit. Images are recorded in the verified server release; local
`.env` image overrides do not control production.

| Variable | Default / requirement | Purpose |
| --- | --- | --- |
| `SYSTEM_COLLECTION_ENABLED` | `true` | Run persistent generic collection independently of previews |
| `SYSTEM_LIVE_ENABLED` | `false` in service defaults | Permit temporary in-memory previews |
| `SYSTEM_LIVE_ALLOWED_HOSTS` | Operator configuration | Allowed generic upstream brokers |
| `SYSTEM_LIVE_DATA_SOURCE` | `broker` | `simulated` replaces upstream brokers with generated preview data |
| `SYSTEM_LIVE_CONNECT_TIMEOUT_SECONDS` | `15` | Upstream broker connection deadline for previews |
| `SYSTEM_CONNECTION_CHECK_TIMEOUT_SECONDS`, `SYSTEM_CONNECTION_CHECK_CONCURRENCY` | `8`, `4` | Deadline and parallelism of an administrator's on-demand broker connection check |
| `SYSTEM_LIVE_CREDENTIALS` | Private JSON mapping | Credential reference to MQTT username/password |
| `SYSTEM_LIVE_SOCKS_PROXIES` | Private JSON mapping | Exact broker or HTTP API host to SOCKS route |
| `SYSTEM_BROKER_ROUTES` | `[]`; a private TACTIC secret in production | Operator broker routes: covered hosts or suffixes, SOCKS5 proxy, optional login and TLS requirement; see [Broker routes](../operations/system-collection.md#broker-routes) |
| `SYSTEM_HTTP_ALLOWED_ORIGINS` | `[]` | Origins (`https://host` or `http://host:port`) of the HTTP APIs that may be polled; see [HTTP sources](../operations/system-collection.md#http-sources) |
| `SYSTEM_HTTP_CREDENTIALS` | Private JSON mapping | Credential reference to a bearer token, a Basic login or a token under a named header |
| `SYSTEM_HTTP_MIN_POLL_SECONDS` | `1` | Shortest time between two requests for one request path (1–3600) |
| `CREDENTIAL_ENCRYPTION_KEY` | empty (optional secret) | 32-byte KEK (base64url or 64 hex chars) wrapping per-record AES-256-GCM DEKs for DB-stored source credentials (`source_credentials`) |
| `CREDENTIAL_ENCRYPTION_KEY_PREVIOUS` | empty (optional secret) | Previous 32-byte KEK kept during zero-downtime key rotation until `POST /v1/source-credentials/rotate-kek` re-wraps all rows |
| `SYSTEM_ALLOW_UNRESTRICTED_SOURCES` | `false` | Opt-in for a single-operator appliance: members may name MQTT brokers and HTTP hosts outside the allowlists. Such a host is resolved when its connection opens and refused if any address is loopback, link-local (cloud metadata), multicast, reserved, or on a network the container is attached to (the stack's own database and services, the Docker host). Other private networks, such as a plant LAN, stay reachable; list a refused host in `SYSTEM_LIVE_ALLOWED_HOSTS` or `SYSTEM_HTTP_ALLOWED_ORIGINS` to allow it |
| `PUSH_INGEST_MAX_BYTES` | `1048576` | Maximum request body size in bytes (`1024–16777216`) accepted by `POST /v1/ingest` and `POST /v1/ingest/otlp` before returning `413` |
| `PUSH_INGEST_MAX_BATCH_SIZE` | `5000` | Maximum samples per push ingest request (`1–50000`) before returning `413` |
| `PUSH_INGEST_MAX_INFLIGHT` | `8` | Maximum concurrent push ingest DB commits per API process (`1–128`) before failing fast with `503` + `Retry-After` |
| `PUSH_INGEST_QUEUE_TIMEOUT_SECONDS` | `0.5` | Maximum seconds a push ingest request waits for an inflight commit slot before failing fast with `503` + `Retry-After` |

See [Deployment modes](../operations/deployment-modes.md) and [Collection](../operations/system-collection.md) for deployment and catalog setup.

## Troubleshooting by variable group

| Symptom | Likely variables | First action |
| --- | --- | --- |
| Frontend loads but API calls fail | `API_PROXY_TARGET`, `BACKEND_PORT`, `CORS_ALLOWED_ORIGINS` | Align the URL with host/container reachability and CORS |
| Verification/reset links are wrong | `FRONTEND_BASE_URL` | Set the externally reachable frontend URL |
| SMTP delivery fails | `SMTP_*`, `EMAIL_*`, TLS and credential toggles | Match the provider transport and authentication requirements |
| No source telemetry | Catalog selection, `SYSTEM_COLLECTION_ENABLED`, `SYSTEM_LIVE_ALLOWED_HOSTS` | Verify reachability, topic shape, and credentials |
| Managed workload cannot start | `TACTIC_RADAR_IMAGE`, `RADAR_POOL_*`, `TACTIC_RADAR_DEFAULT_*` | Check that a pool replica runs the pinned image and has free capacity |
| Routed broker has no traffic | `SYSTEM_BROKER_ROUTES` | Verify the route covers the host, the `broker-route` node identity and its network reachability |
| HTTP source is blocked | `SYSTEM_HTTP_ALLOWED_ORIGINS`, `SYSTEM_HTTP_CREDENTIALS` | List the source's exact scheme, host and port, and define the login its credential reference names |

## RADAR configuration files

Managed worker resource budgets, queue bounds, reservations and the monitor count
limit are described in [RADAR deployment capacity](../operations/radar-capacity.md).

## Related pages

- [Getting started](../getting-started.md)
- [Developer setup](../development/setup.md)
- [Deployment modes](../operations/deployment-modes.md)
