# Catalogue and collection

How MQTT, HTTP and push sources are admitted, polled or ingested, deduplicated and persisted into TimescaleDB.

Members holding **Manage sources** configure brokers, HTTP APIs, push endpoints, devices, readings and collections under **Sources**, while host allowlists, private SOCKS5 network routes, KEK encryption secrets and retention caps remain under operator control. Catalogue JSON exports (`aberration-system` schema v1) contain structural metadata and effective leaf policies only—never credentials or tokens.

## Data path

```mermaid
flowchart LR
  M["External MQTT brokers & HTTP APIs"] -- "subscribe / GET" --> C["core: SystemCollector<br/>bounded buffer & policy"]
  P["Push & OTLP clients"] -- "POST /v1/ingest*" --> G["core: PushIngestGate"]
  C --> DB[("TimescaleDB<br/>telemetry (log_seq) + collection_state")]
  G --> DB
  DB --> R["mqtt-radar monitors<br/>read by log_seq"]
```

- **Direct ingestion, no internal broker:** `core` (`--role ingest` or `--role all`) connects directly to configured upstream MQTT brokers and HTTP endpoints, committing accepted numeric observations and `collection_state` atomically to TimescaleDB with a monotonically advancing `log_seq`. Push clients write through the same commit-serialized `TelemetrySink`.
- **Stable identities:** catalogue IDs identify definitions across renames; monitors read recorded history from `telemetry` by `reading_id` and `log_seq` rather than connecting to brokers.
- **Ephemeral live previews:** **View live** (`SystemLiveService`, enabled when `SYSTEM_LIVE_ENABLED=true`) opens bounded in-memory subscriptions (45-second idle lease) without writing to PostgreSQL or altering saved recording policies.

## Recording policies

Saving or importing catalogue definitions never starts collection automatically; new readings default to **Off** until explicitly included:

- **Off:** no upstream subscription and no new rows written; previously recorded history stays intact.
- **Every message (`original`, MQTT & Push):** queues every fresh numeric sample (default bounded buffer `10,000` observations; sustained overload drops incoming samples and increments coverage-gap counters).
- **At intervals (`sample`, `1–3600` s, MQTT & HTTP):** emits the latest fresh observation each time its interval elapses, keeping its original event timestamp without synthesizing values during quiet stretches.
- **Discrete readings (`boolean`, `text`, `identifier`):** update `collection_state` (coalesced to at most 1 write/s) without entering numeric `telemetry` history or monitor feeds.
- **MQTT retained messages:** establish initial `collection_state` without counting as fresh telemetry history or live arrival activity.

Changing an active monitor's bound reading or sampling cadence requires stopping that monitor first; `POST /v1/recording/preview` lists affected monitors before `PUT /v1/recording` commits.

## HTTP sources

An **HTTP API** catalogue connection defines `scheme` (`http` or `https`), `host` and `port`. Readings specify a `GET` request path (starting with `/`, percent-encoded) and an RFC 6901 JSON Pointer (`payload_pointer`). Readings sharing the same request path share a single polled request; JSON numeric strings (such as `"21.5"`) parse cleanly as numbers.

`HttpPollWorker` enforces strict outbound safety:

- Sends `GET` requests only to the configured origin, **never follows HTTP redirects**, enforces a 5 s socket timeout and 10 s whole-response deadline, and caps response bodies at `64 KiB`.
- **Polling cadence:** each distinct path polls at `max(SYSTEM_HTTP_MIN_POLL_SECONDS, min_recorded_reading_interval)` (live previews poll every 5 s, floored at `SYSTEM_HTTP_MIN_POLL_SECONDS`).
- **Source timestamp deduplication:** setting a reading's `timestamp_pointer` (for example `/observed_at`) skips storing unchanged measurements across repeated polls. Deduplication watermarks advance only after the PostgreSQL transaction commits.
- **Error backoff:** `401`/`403` (or permanent `4xx` across all paths on the source) halt polling immediately into an `error` state and back off from 5 minutes up to 1 hour (or until **Reconnect recording** is clicked) so rejected credentials are never hammered. `5xx`, `408`, `429` and network errors back off per path (honoring `Retry-After` up to 1 hour) while healthy sibling paths continue polling.

| Variable | Purpose |
| --- | --- |
| `SYSTEM_HTTP_ALLOWED_ORIGINS` | JSON list of permitted `scheme://host[:port]` origins (exact scheme, host and port match). |
| `SYSTEM_HTTP_CREDENTIALS` | JSON map of credential references to `{"token": "…"}` (Bearer), `{"username": "…", "password": "…"}` (Basic) or `{"token": "…", "header": "X-API-Key"}`. |
| `SYSTEM_HTTP_MIN_POLL_SECONDS` | Minimum interval in seconds between polls to any single path (`1–3600`, default `1`). |

MQTT allowlists and MQTT credentials never apply to HTTP sources, preventing cross-protocol credential leakage. Hosts mapped in `SYSTEM_LIVE_SOCKS_PROXIES` route through that SOCKS5 proxy for both MQTT and HTTP. TLS always verifies certificates and hostnames against the system CA store.

## Push and OTLP sources

A **`push`** catalogue connection opens no outbound sockets. Instead, source managers issue scoped `offkey_ingest_*` bearer tokens (`POST /v1/sources/{connection_id}/tokens`, stored as SHA-256 digests) used exclusively against:

- `POST /v1/ingest`: batched JSON (`{samples, idempotency_key?}`) or `application/x-ndjson`. Readings match `metric` (or `service/metric`).
- `POST /v1/ingest/otlp`: OTLP/HTTP JSON `ExportMetricsServiceRequest` (`gauge`, delta `sum` and non-monotonic cumulative `sum`; monotonic cumulative counters and histograms return structured rejection reasons). Readings match `service.name/instance/metric{k=v,...}` (omitting absent segments).

Push ingestion acknowledges with `200 OK` **only after durable TimescaleDB commit**. Supplying an `Idempotency-Key` (header or JSON field) caches the committed outcome for 24 hours in `ingest_idempotency_keys` (`409` if reused with a different payload). Request size and concurrency are bounded by `PUSH_INGEST_MAX_BYTES` (`1 MiB`), `PUSH_INGEST_MAX_BATCH_SIZE` (`5,000`), `PUSH_INGEST_MAX_INFLIGHT` (`8`) and `PUSH_INGEST_QUEUE_TIMEOUT_SECONDS` (`0.5` s), failing fast with `503` + `Retry-After` under database contention or release maintenance.

## MQTT client policy and session persistence

`SystemCollector` and `SystemLiveService` connect directly to upstream brokers via Eclipse Paho MQTT v2 (supporting TCP and WebSocket transports, system-CA TLS verification, SOCKS5 proxies with remote DNS resolution and QoS 1 subscriptions):

| Client | Session mode | Keepalive & timeouts | Failure & reconnect behavior |
| --- | --- | --- | --- |
| **`SystemCollector`** (`core` `ingest` role) | Persistent (`clean_session=False`, deterministic 23-char client ID `abr<hash>`) **when every subscribed reading on the broker defines `timestamp_pointer`**; otherwise `clean_session=True` | `30 s` keepalive, `5 s` connect timeout, `64 KiB` max payload | Paho `1–30 s` network reconnect; immediate disconnect + exponential supervisor backoff on `CONNACK`/`SUBACK` auth refusal so bad credentials are not retried in a tight loop. |
| **`SystemLiveService`** (UI live preview) | Always `clean_session=True` (`aberration-live-<uuid>`) | `30 s` keepalive, `SYSTEM_LIVE_CONNECT_TIMEOUT_SECONDS` (`15 s`) deadline | Terminates preview worker after the timeout window and surfaces diagnostics with **Retry** in the UI. |

Why persistent sessions require `timestamp_pointer`: when `clean_session=False`, an MQTT broker queues QoS 1 messages while `core` restarts and delivers them on reconnect. Source timestamps place those queued readings at their true measurement times; without source timestamps, delayed broker backlog would be stamped with post-reconnect arrival times. Reconnects that cannot resume a broker session increment `session_gaps` in collection diagnostics. Note that Paho acknowledges QoS 1 deliveries upon buffering in collector memory, so an abrupt `SIGKILL` (unlike a graceful stop, which drains pending batches) can still lose the last few seconds of buffered messages.

## Deduplication and write throughput

Samples are uniquely keyed by `(reading_id, timestamp)`. Duplicate `(reading_id, timestamp)` arrivals across MQTT QoS 1 replays, HTTP polls or push retries are ignored via `ON CONFLICT DO NOTHING` (`deduplicated` in push responses). High-frequency sources (`> 1 Hz`) should include millisecond or microsecond timestamps.

Because RADAR monitors consume `telemetry` strictly by `log_seq`, every write transaction—collector batch or push request—acquires a single PostgreSQL advisory lock from insert through commit:

- On a 4-core server, serialized commit throughput reaches roughly **8,000 rows/s** (~0.7 s for a full 5,000-row push batch).
- `SystemCollector` drains up to `5,000` buffered rows per lock turn so pull collection stays caught up alongside concurrent push batches. If queue depth grows continuously under heavy push load, batch push payloads into fewer, larger requests or split high-volume push workloads onto a dedicated stack.
- Benchmark your own PostgreSQL host (using a temporary scratch database) with:
  ```bash
  uv run --project backend python backend/scripts/benchmark_telemetry_writes.py \
    --server postgresql://postgres:postgres@127.0.0.1:5432/postgres
  ```

## Reconfiguration, credentials and retention

- **Zero-disruption reload:** when catalogue or recording revisions change, `SystemCollector` restarts only the specific brokers or HTTP pollers whose connection parameters or admitted readings changed, clearing stale buffer entries for remapped readings while leaving unaffected connections running.
- **Database-stored credentials & unrestricted appliance mode:** when `CREDENTIAL_ENCRYPTION_KEY` is set, `SystemCollector` hot-reloads envelope-encrypted `source_credentials` edits within two seconds (supporting zero-downtime KEK rotation via `CREDENTIAL_ENCRYPTION_KEY_PREVIOUS` and `POST /v1/source-credentials/rotate-kek`). On single-operator appliances, `SYSTEM_ALLOW_UNRESTRICTED_SOURCES=true` permits hosts outside static allowlists while blocking loopback, link-local/cloud-metadata, multicast and container-attached private networks at connection resolution time.
- **Fenced single writer:** `SystemCollector` holds `SYSTEM_INGRESS_LOCK` and verifies ownership fences on every database commit batch so overlapping tasks during failover cannot commit stale callbacks.
- **Retention and storage cap:** `TELEMETRY_RETENTION_DAYS` (`1–365`, default `14`) governs TimescaleDB retention policies across `telemetry`, `monitoring_evidence`, `anomalies` and continuous aggregates; `TELEMETRY_COMPRESS_AFTER_HOURS` (default `24`) compresses completed `telemetry` chunks; and optional `TELEMETRY_STORAGE_CAP_GB` runs a 15-minute job that drops the oldest completed daily chunks whenever telemetry + evidence exceed the byte budget (never dropping the current UTC day).

## Broker routes

A broker route (`SYSTEM_BROKER_ROUTES`) connects `core` to private upstream MQTT networks over a SOCKS5 sidecar (`broker-route`, a singleton pre-seeded Tailscale container listening on internal port `1055`):

| Inventory / Vault key | Location | Purpose |
| --- | --- | --- |
| `broker_route_enabled` | inventory | Deploy the `broker-route` Swarm service and route secret (default `false`). |
| `broker_route_name` | inventory | Route identifier in `SYSTEM_BROKER_ROUTES`. |
| `broker_route_hosts`, `broker_route_host_suffixes` | inventory | Exact hosts or `.domain` suffixes covered by this route (covered hosts need no separate `SYSTEM_LIVE_ALLOWED_HOSTS` entry). |
| `broker_route_require_tls` | inventory | Enforce TLS on all covered brokers. |
| `broker_route_tailscale_extra_args`, `broker_route_tailscale_hostname` | inventory | Tailscale control-server flags and node hostname. |
| `broker_route_state_dir`, `broker_route_seed_dir` | inventory | Manager NFS export directory and private operator seed path for `tailscaled.state`. |
| `broker_route_mqtt_username`, `broker_route_mqtt_password` | vault | Shared MQTT login for covered brokers (or `broker_route_anonymous: true`). |

Explicit per-source `credential_ref` and `SYSTEM_LIVE_SOCKS_PROXIES` overrides take precedence over route defaults.

Deployments never auto-register VPN nodes. To enroll a new `broker-route` identity once:

1. On a trusted workstation, run the pinned Tailscale container image against an empty state directory with matching `TS_EXTRA_ARGS` and `TS_HOSTNAME`, completing authentication with the upstream network's key or login URL.
2. Stop the container immediately once connected (never run two instances from one state file) and copy `tailscaled.state` into `broker_route_seed_dir` on the control host so the next deploy seeds the manager's NFS export.

## Upgrades

Always apply schema changes through the packaged migration runner (`python -m aberration_core --role migrate` or the production release playbook) with writers stopped—never execute individual SQL files manually. Databases predating `000_baseline.sql` require a clean [database reset](production.md#schema-baseline-and-database-reset).
