# Environment variables

Runtime configuration variables across local Compose, the self-hosted appliance and production Swarm, organized by subsystem.

## Configuration files

| File | Purpose | Commit policy |
| --- | --- | --- |
| `.env.example` | Tracked local-development template | Commit-safe placeholders only |
| `.env.appliance.example` | Tracked self-hosted appliance template | Commit-safe placeholders only |
| `.env` | Active local Compose or appliance environment | Git-ignored; never commit |
| `infra/ansible/inventories/prod/group_vars/all/vault.yml.example` | Production Ansible Vault template | Placeholders only |
| GitHub `production` environment | Encrypted production/demo vaults, inventories and OIDC secrets | Private secrets |

Create a local `.env` from the development template:

=== "Bash"

    ```bash
    cp .env.example .env
    ```

=== "PowerShell"

    ```powershell
    Copy-Item .env.example .env
    ```

!!! important
    Never commit real credentials, tokens or generated keys. Production values are rendered from encrypted Ansible Vault files; see [GitHub setup](../operations/github-setup.md).

## Secret validation rules

Outside disposable local development, services refuse to start if any secret still contains placeholder substrings (such as CHANGE_ME or REPLACE_ME, case-insensitive). `JWT_SECRET`—and `RADAR_CHECKPOINT_SECRET` in production and on the appliance—must be at least 32 high-entropy characters:

```bash
openssl rand -hex 32
```

| Secret variable | Requirement |
| --- | --- |
| `JWT_SECRET` | Unique signing key (`>= 32` random characters); never share across environments |
| `RADAR_CHECKPOINT_SECRET` | Unique HMAC key (`>= 32` random characters) signing runtime checkpoints |
| `POSTGRES_PASSWORD`, `CORE_DATABASE_PASSWORD`, `RADAR_DATABASE_PASSWORD` | Unique passwords per PostgreSQL role |
| `CREDENTIAL_ENCRYPTION_KEY` | 32-byte key (64 hex chars or base64url) wrapping database-stored source credentials |
| `EMAIL_PASSWORD` | SMTP password or provider API key when authenticated mail is enabled |
| `ANTHROPIC_API_KEY` | Server-side API key for the optional hosted chat assistant and automated component reviewer |
| `DEMO_VIEWER_PASSWORD` | Dedicated 32–72 byte server-only password when `DEMO_MODE` is active |

## Optional public demo

Use these settings exclusively on an isolated demo deployment; see [Public demo](../operations/public-demo.md).

| Variable | Default and meaning |
| --- | --- |
| `DEMO_MODE` | `false`; enables the gateway's read-only anonymous request allowlist |
| `DEMO_VIEWER_EMAIL` | Dedicated internal viewer account email (required when `DEMO_MODE` is enabled) |
| `DEMO_VIEWER_PASSWORD` | Server-only password for the viewer account (mounted at `/run/secrets/DEMO_VIEWER_PASSWORD` in Swarm) |
| `DEMO_GUEST_REQUESTS_PER_MINUTE` | `600` (`10–6000`); per-IP anonymous request budget per gateway process |
| `DEMO_FEEDS_JSON` | Pinned upstream station selection JSON shared by the demo relay and initializer |
| `DEMO_RELAY_HOST` | `demo-broker`; internal destination broker for sanitized demo traffic |

## Application and HTTP

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `APP_NAME` | `aberration` (required) | Application title in OpenAPI metadata; non-empty string |
| `ENVIRONMENT` | `development` | Runtime environment name (`development`, `production`) |
| `DEBUG` | `false` | FastAPI debug toggle; keep `false` outside local debugging |
| `BACKEND_PORT` | `8000` | Published host port for `core` in local Compose |
| `FRONTEND_PORT` | `5173` | Published host port for `frontend` in local Compose |
| `FRONTEND_BASE_URL` | `http://localhost:5173` | Externally reachable web app origin used in emailed links |
| `CORS_ALLOWED_ORIGINS` | Local frontend & API origins | JSON array of permitted browser origins |
| `PIPELINE_READS_PER_MINUTE` | `120` | Per-member rate budget (`>= 1`) for pipeline/graph inspection endpoints |
| `API_PROXY_TARGET` | `http://core:8000` | Development Vite `/api` proxy target (`http://localhost:8000` when running Vite on the host; legacy `VITE_API_URL` is also honored). Production Nginx images proxy `/api` on their own origin |

## Authentication

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `JWT_SECRET` | Placeholder in `.env.example` | Access-token signing secret (`>= 32` characters) |
| `ALGORITHM` | `HS256` | JWT signing algorithm |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | Access-token lifetime in minutes (`> 0`) |
| `SUPERUSER_MAIL` | `admin@example.com` | Recipient address for `aberration_core.bootstrap_admin` |

## Email

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `EMAIL_NOTIFICATIONS_ENABLED` | `true` (`false` on appliance) | Set `false` to run without SMTP; when `true`, `SMTP_SERVER`, `EMAIL_FROM` and `ANOMALY_ALERT_RECIPIENTS` are required |
| `EMAIL_USERNAME` | `off-key` | SMTP username when `USE_CREDENTIALS=true` |
| `EMAIL_PASSWORD` | Placeholder in `.env.example` | SMTP password when `USE_CREDENTIALS=true` |
| `EMAIL_FROM` | `off-key@example.com` | Verified sender address |
| `SMTP_SERVER` | `mailpit` | SMTP relay hostname |
| `SMTP_PORT` | `1025` | SMTP TCP port (`1–65535`) |
| `MAIL_STARTTLS` | `false` | Negotiate STARTTLS (enable on port `587` in production) |
| `MAIL_SSL_TLS` | `false` | Use implicit TLS |
| `USE_CREDENTIALS` | `false` | Authenticate to the SMTP server |
| `VALIDATE_CERTS` | `false` | Verify SMTP TLS certificates (enable outside local Mailpit) |
| `ANOMALY_ALERT_RECIPIENTS` | `admin@example.com` | Comma-separated recipients for batched once-per-minute alarm emails |

## Hosted assistant

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | Empty | Anthropic API key enabling the server-hosted chat assistant and `reviewer` component promotion policy; when empty, members connect their own MCP agent instead |
| `ASSISTANT_MODEL` | `claude-opus-5-5` | Model identifier used by the hosted assistant and automated component reviewer |
| `ASSISTANT_EFFORT` | `high` | Reasoning effort level: `low`, `medium`, `high`, `xhigh` or `max` |
| `ASSISTANT_MAX_STEPS` | `40` | Maximum model tool-call turns per chat reply before stopping |
| `ASSISTANT_RUN_MINUTES` | `20` | Reply timeout in minutes after which an unfinished turn is marked stopped so the member can send a new message |

## Component sandbox

`core` compiles and replays custom Rust WebAssembly components inside unshared Linux user, network, mount and PID namespaces (`unshare` + `chroot`). When `COMPONENTS_DIR`, `COMPONENT_BUILD_DIR` or `COMPONENT_HOST` is unset, `core` still serves prebuilt components from `COMPONENT_LIBRARY_DIR` and returns `503` on new source builds.

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `COMPONENT_LIBRARY_DIR` | `components/release` | Directory of trusted built-in `.wasm` artifacts (`/usr/local/share/aberration/components` inside `core` and `mqtt-radar` images) |
| `COMPONENTS_DIR` | Unset | Path to `components/` (`wit/component.wit`, `guest/`, `template/` and offline `Cargo.lock`) |
| `COMPONENT_BUILD_DIR` | Unset | Persistent writable build cache directory enabling sub-second incremental Rust rebuilds |
| `COMPONENT_HOST` | Unset | Path to the `aberration-host` Wasmtime runner binary (`/usr/local/bin/aberration-host` in `components/Dockerfile`) |
| `COMPONENT_BUILD_SECONDS` | `90` | Wall-clock timeout in seconds per sandbox `cargo build` |
| `COMPONENT_REPLAY_SECONDS` | `30` | Wall-clock timeout in seconds per sandbox component or graph replay |
| `COMPONENT_REPLAY_TICKS` | `200000` | Maximum recent ticks evaluated in a single sandbox replay |
| `COMPONENT_BUILD_MEMORY_MB` | `3072` | Virtual address-space ceiling (MiB) per build subprocess (size container memory limit above this value when enabling live builds) |

## PostgreSQL and TimescaleDB

Services authenticate with dedicated least-privilege database logins provisioned by the `database-roles` startup job (`python -m off_key_core.db.roles apply`), reserving the superuser (`POSTGRES_USER` / `POSTGRES_PASSWORD`) strictly for container startup, backups and role setup:

- `aberration_core`: owns the schema and runs migrations without PostgreSQL superuser privileges.
- `aberration_radar`: used by `mqtt-radar` and its monitor children; restricted to runtime data tables with no read access to member credentials, sessions, agent keys, source credentials or push tokens. (`RADAR_DATABASE_URL`, when set, overrides individual connection variables for RADAR.)

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `POSTGRES_USER` | `postgres` | Database container superuser (used by `timescaledb` and `database-roles` only) |
| `POSTGRES_PASSWORD` | Placeholder in `.env.example` | Superuser password |
| `CORE_DATABASE_PASSWORD` | `local-development-core-password` | Password provisioned for `aberration_core` |
| `RADAR_DATABASE_PASSWORD` | `local-development-radar-password` | Password provisioned for `aberration_radar` |
| `POSTGRES_DB` | `off_key` | Database name |
| `POSTGRES_HOST` | `timescaledb` | PostgreSQL hostname reachable by backend services |
| `POSTGRES_PORT` | `5432` | PostgreSQL TCP port (`1–65535`) |

## RADAR worker pool and workload orchestration

`core` schedules monitors and preflight checks as rows in `radar_workloads`; `mqtt-radar` replicas lease matching rows and supervise them as child processes without Docker socket access.

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `RADAR_POOL_REPLICAS` | `1` (`2` in production) | Number of `mqtt-radar` pool containers |
| `RADAR_POOL_CAPACITY` | `8` (`6` on appliance) | Maximum concurrent child processes per replica (`1–256`) |
| `RADAR_POOL_RUNTIME` | `mqtt-radar` image tag | Runtime identifier claimed by the replica; must match `TACTIC_RADAR_IMAGE` (pinned to `appliance` in `compose.appliance.yml`) |
| `TACTIC_RADAR_IMAGE` | `${MQTT_RADAR_IMAGE}` | Runtime identifier `core` writes onto new `radar_workloads` rows |
| `TACTIC_POOL_MEMORY_LIMIT` | `512m` (`384m` on appliance) | Hard RSS limit per child process tree enforced by the pool (`exit 137`) |
| `TACTIC_POOL_RESTART_MONITORS` | `true` | Automatically restart crashed monitor children within the crash backoff budget |
| `TACTIC_RADAR_WORKLOAD_LIFECYCLE` | `ephemeral` (`persistent` on appliance & `local-up`) | `ephemeral` or `persistent` workload retention across restarts |
| `TACTIC_PIPELINE_AUTHORING_ENABLED` | `true` | Permits authoring and starting new pipeline/graph monitors; `false` freezes new authoring while keeping active monitors, inspection and stops operational |
| `TACTIC_PIPELINE_PREFLIGHT_TIMEOUT_SECONDS` | `90` | Preflight validation timeout (`5–300` s) |
| `TACTIC_PIPELINE_HEARTBEAT_TIMEOUT_SECONDS` | `120` | First healthy worker heartbeat deadline (`10–600` s) |
| `TACTIC_PIPELINE_PHASE_TIMEOUT_SECONDS` | `900` | Maximum duration in any other open activation phase (`60–7200` s) |
| `TACTIC_PIPELINE_MAX_CONCURRENT_PREFLIGHTS`, `TACTIC_PIPELINE_MAX_CONCURRENT_TRANSITIONS` | `2`, `8` | Concurrency caps on parallel preflights and lifecycle transitions |
| `TACTIC_RADAR_DEFAULT_MEMORY_LIMIT_MB`, `TACTIC_RADAR_DEFAULT_MAX_QUEUE_SIZE` | `384`, `256` | Soft child RSS threshold and pending-evidence queue bound; see [RADAR capacity](../operations/radar-capacity.md) |
| `TACTIC_RADAR_MAX_ACTIVE_MONITORS` | `20` (`6` on appliance) | Fleet-wide active + pending monitor ceiling |
| `RADAR_CHECKPOINT_SECRET` | Development placeholder; Swarm secret in production | HMAC-SHA256 signing secret for `radar_runtime_checkpoints`; see [RADAR recovery](../operations/radar-recovery.md) |
| `RADAR_FATAL_PERSIST_RETRY_SECONDS` | `5` | Retry interval (`> 0` and `<= 30` s) while a quarantined failed child persists its terminal status |

## Forecast service

Host-backed model components (`timestral-forecaster@0.1.0` and `window-scorer@0.1.0`) query `off-key-forecast`; see [Forecast service](../operations/forecast-service.md).

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `FORECAST_API_URL` | Empty (`http://forecast:8020` in production) | Internal URL of the primary CPU model inference service, read by `mqtt-radar` and `core` (`core` also checks `TACTIC_FORECAST_API_URL`) |
| `FORECAST_API_TOKEN` | Unset (Swarm secret in production) | Shared bearer token authenticating calls between `core` / `mqtt-radar` and `forecast` |
| `FORECAST_API_TIMEOUT` | `10` | Per-request timeout in seconds (`> 0` and `<= 120`) |
| `GPU_INFERENCE_API_URL` | Empty | Optional secondary GPU/CUDA inference service merged and routed by model ID via `InferenceRouter` |
| `GPU_INFERENCE_API_TOKEN` | Unset (falls back to `FORECAST_API_TOKEN`) | Optional dedicated bearer token for `GPU_INFERENCE_API_URL` |
| `FORECAST_API_HOST`, `FORECAST_API_PORT` | `0.0.0.0`, `8020` | Listen address and port of `off-key-forecast` |
| `FORECAST_CACHE_DIR` | `/models` | Volume mount path where downloaded Hugging Face weights are cached |
| `FORECAST_TIMESTRAL_MODELS` | Four Timestral checkpoints | Comma-separated checkpoints offered by the service (`repo@commit` pins exact revisions in production) |
| `FORECAST_TIMESTRAL_REVISION` | `main` | Default Hugging Face revision for entries without an `@commit` suffix |
| `FORECAST_TORCH_THREADS` | `2` | PyTorch CPU intra-op threads per inference (`1–64`) |
| `FORECAST_MAX_CONCURRENT_INFERENCES` | `2` | Maximum concurrent inference calls executed per worker (`1–32`) |
| `FORECAST_NAIVE_SEASON_LENGTHS` | `1,24,96,144,168,288` | Season lengths registered for zero-weight seasonal-naive baselines |
| `HF_TOKEN` | Unset | Optional Hugging Face token (needed only for private checkpoints) |

## Runtime roles, retention and logging

| Variable | Development default | Purpose / validation |
| --- | --- | --- |
| `ABERRATION_ROLE` | `all` | Default `aberration-core` role(s) when `--role` is omitted (`all`, `api`, `control`, `ingest`, `migrate`, or comma-separated roles such as `control,ingest`) |
| `TELEMETRY_RETENTION_DAYS` | `14` | Retention window in days (`1–365`) for `telemetry`, `monitoring_evidence`, `anomalies` and continuous aggregates (reconciled on `core` startup) |
| `TELEMETRY_STORAGE_CAP_GB` | Empty | Optional decimal-GB ceiling (`0.1–100000`) for telemetry + evidence; drops oldest completed daily chunks every 15 minutes when exceeded |
| `TELEMETRY_COMPRESS_AFTER_HOURS` | `24` | Age in hours (`24–8760`) before completed `telemetry` chunks are compressed by `reading_id` |
| `METRICS_PORT` | Empty (`9464` in production) | Internal port (`1024–65535`) exposing Prometheus metrics on `core` and `mqtt-radar` |
| `LOG_LEVEL` | `INFO` | Python log level |
| `LOG_FORMAT` | `simple` (`json` in production) | `simple` human-readable lines or structured single-line `json` |
| `LOG_REDACT_PII` | `true` | Redact personal data in log records |
| `LOG_PII_DEBUG_UNMASK` | `false` | Keep `false` in all shared and production deployments |
| `ENABLE_REQUEST_LOGGING` | `true` | Gateway HTTP access logging toggle |
| `ENABLE_PERFORMANCE_LOGGING` | `true` | Gateway request timing logging toggle |
| `LOG_CORRELATION_HEADER` | `X-Correlation-ID` | Inbound/echoed request correlation header (`1–128` characters matching `[A-Za-z0-9._:-]`) |

## Collection ingress, credentials and push bounds

See [Catalogue and collection](../operations/system-collection.md) for upstream network policies and throughput tuning.

| Variable | Default / requirement | Purpose |
| --- | --- | --- |
| `SYSTEM_COLLECTION_ENABLED` | `true` | Enable persistent `SystemCollector` MQTT/HTTP recording |
| `SYSTEM_LIVE_ENABLED` | `false` (`true` on appliance & `local-up`) | Enable temporary bounded in-memory live previews |
| `SYSTEM_LIVE_ALLOWED_HOSTS` | `[]` | JSON list of permitted upstream MQTT broker hostnames/IPs |
| `SYSTEM_LIVE_DATA_SOURCE` | `broker` | `broker` for real connections; `simulated` for offline synthetic preview feeds |
| `SYSTEM_LIVE_CONNECT_TIMEOUT_SECONDS` | `15` | Connection/recovery timeout in seconds for UI live previews |
| `SYSTEM_CONNECTION_CHECK_TIMEOUT_SECONDS`, `SYSTEM_CONNECTION_CHECK_CONCURRENCY` | `8`, `4` | Timeout and parallelism for on-demand `POST /v1/brokers/check` probes |
| `SYSTEM_LIVE_CREDENTIALS` | `{}` | JSON map from `credential_ref` to MQTT `{"username", "password"}` |
| `SYSTEM_LIVE_SOCKS_PROXIES` | `{}` | JSON map from exact MQTT or HTTP hostname to SOCKS5 proxy settings |
| `SYSTEM_BROKER_ROUTES` | `[]` (Swarm secret in production) | Operator broker routes (hosts/suffixes, SOCKS5 proxy, optional login and TLS requirement) |
| `SYSTEM_HTTP_ALLOWED_ORIGINS` | `[]` | JSON list of permitted `scheme://host[:port]` origins for HTTP API polling |
| `SYSTEM_HTTP_CREDENTIALS` | `{}` | JSON map from `credential_ref` to Bearer, Basic or custom-header HTTP tokens |
| `SYSTEM_HTTP_MIN_POLL_SECONDS` | `1` | Minimum seconds between HTTP `GET` polls to any single path (`1–3600`) |
| `CREDENTIAL_ENCRYPTION_KEY` | Empty | 32-byte KEK (base64url or 64 hex chars) wrapping AES-256-GCM DEKs in `source_credentials` |
| `CREDENTIAL_ENCRYPTION_KEY_PREVIOUS` | Empty | Prior 32-byte KEK retained during key rotation until `POST /v1/source-credentials/rotate-kek` completes |
| `SYSTEM_ALLOW_UNRESTRICTED_SOURCES` | `false` | Appliance opt-in allowing non-allowlisted MQTT/HTTP hosts while blocking loopback, link-local, multicast and container-attached networks |
| `INGEST_MAX_PAST_SECONDS`, `INGEST_MAX_FUTURE_SECONDS` | `3600`, `300` | Accepted event-timestamp skew bounds relative to receipt time during ingestion |
| `PUSH_INGEST_MAX_BYTES` | `1048576` | Maximum request body bytes (`1024–16777216`) on `POST /v1/ingest*` (`413` above limit) |
| `PUSH_INGEST_MAX_BATCH_SIZE` | `5000` | Maximum samples per push request (`1–50000`) |
| `PUSH_INGEST_MAX_INFLIGHT` | `8` | Maximum concurrent push database commits per API process (`1–128`) before returning `503` + `Retry-After` |
| `PUSH_INGEST_QUEUE_TIMEOUT_SECONDS` | `0.5` | Seconds a push request waits for an inflight commit slot before failing fast with `503` |

## Quick triage by variable group

| Symptom | Variables to check | Action |
| --- | --- | --- |
| Browser `/api` requests fail | `API_PROXY_TARGET`, `BACKEND_PORT`, `CORS_ALLOWED_ORIGINS` | Match proxy target and CORS origins to host vs container networking |
| Invitation or reset links point to `localhost` | `FRONTEND_BASE_URL` | Set to the public HTTPS dashboard URL |
| Emails fail to send | `EMAIL_NOTIFICATIONS_ENABLED`, `SMTP_*`, `EMAIL_*`, `MAIL_STARTTLS`, `VALIDATE_CERTS` | Align transport flags and credentials with your SMTP provider |
| MQTT or HTTP source blocked | `SYSTEM_LIVE_ALLOWED_HOSTS`, `SYSTEM_HTTP_ALLOWED_ORIGINS`, `SYSTEM_BROKER_ROUTES`, `SYSTEM_ALLOW_UNRESTRICTED_SOURCES` | Allowlist the exact host or `scheme://host:port` origin and verify credentials |
| Monitors stay `pending` | `TACTIC_RADAR_IMAGE`, `RADAR_POOL_RUNTIME`, `RADAR_POOL_CAPACITY`, `TACTIC_RADAR_MAX_ACTIVE_MONITORS` | Ensure `mqtt-radar` runs the pinned runtime with free capacity slots |

## Related pages

- [Getting started](../getting-started.md)
- [Deployment modes](../operations/deployment-modes.md)
- [RADAR capacity](../operations/radar-capacity.md)
