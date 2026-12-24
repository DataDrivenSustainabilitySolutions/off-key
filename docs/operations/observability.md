# Worker observability

Container log aggregation, Prometheus metrics, Alertmanager notifications and Grafana dashboards for production Swarm workers.

## Topology and resource budgets

Stateful observability services—**Loki**, **Prometheus**, **Alertmanager** and **Grafana**—run on a single designated worker node (`observability_data_node`, requiring at least 3 GiB free RAM at deploy time). Lightweight per-node agents—**Alloy**, a read-only **Docker socket log proxy**, a 30-second **log canary** and **node-exporter**—run once on every active Swarm worker. None of these tasks run on the Swarm manager, preserving manager headroom for orchestration, SSH and ingress.

| Service | Placement | CPU / Memory limit |
| --- | --- | --- |
| Loki | `observability_data_node` | `1.0` CPU / `1 GiB` (7-day retention, 256 MiB WAL replay cap, ingestion halted at 85% disk) |
| Prometheus | `observability_data_node` | `0.5` CPU / `512 MiB` (15-day retention, 3 GB cap) |
| Grafana | `observability_data_node` | `0.5` CPU / `512 MiB` |
| Alertmanager | `observability_data_node` | `0.25` CPU / `128 MiB` |
| Alloy | Global (workers only) | `0.5` CPU / `256 MiB` |
| Docker log proxy | Global (workers only) | `0.25` CPU / `64 MiB` |
| Node exporter | Global (workers only) | `0.1` CPU / `64 MiB` |
| Log canary | Global (workers only) | `0.05` CPU / `16 MiB` |

Storage uses a dedicated sparse ext4 loopback image (`/var/lib/offkey-observability/storage.ext4`, capped at `20 GiB` with a `10 GiB` host disk reserve) mounted at `/srv/offkey-observability` via its own systemd unit before Docker starts. Unmounted directory permissions reject Loki/Grafana UIDs so services fail closed rather than filling the host root disk if the mount fails. Moving `observability_data_node` to another worker requires stopping the services and copying the image file explicitly.

## Log collection and Docker socket isolation

Only the per-node proxy mounts `/var/run/docker.sock`, exposing a local Unix socket volume to that node's Alloy container while denying all `POST`/`DELETE`, `exec`, archive, secret and Swarm admin endpoints. No observability container publishes a host TCP port; Grafana is reachable exclusively through Traefik + `oauth2-proxy` at `https://grafana.aberration.app`.

Alloy tails containers in the stack's namespace only, keeping Loki stream labels low-cardinality (`service`, `worker`, `level`) while leaving high-cardinality identifiers (`service_id`, `run_id`, correlation IDs) inside JSON log lines. Every 30 seconds, each worker's canary emits a heartbeat log line; `check-observability-prod` queries Loki for fresh canary records from every active worker to prove end-to-end discovery, tailing, delivery and query health.

## Prometheus metrics and alerting

`core` and every `mqtt-radar` pool replica expose Prometheus metrics on internal port `9464` (`METRICS_PORT`), scraped every 30 seconds alongside per-worker node exporters (host disk usage and backup timer textfiles under `/var/lib/offkey-node-metrics`):

- **Collection & push ingest:** received, accepted, invalid and dropped observations; writer queue depth, batch retries and last commit timestamp; push batch accept/deduplicate/reject and refusal counters.
- **Monitors & RADAR pool:** monitors by lifecycle stage, recent run failures, heartbeat age, `log_seq` lag behind `telemetry`, active/healthy pool child counts, lease age, resident memory (RSS) and counters for child crashes, OOM kills (`exit 137`) and lost leases.
- **PostgreSQL & backups:** database byte size, connection utilization vs `max_connections`, SQLAlchemy pool usage, WAL segment archive successes/failures and systemd base-backup / off-host `restic` timer outcomes.

Alert rules in `infra/stack/prometheus-alerts.yml` (unit-tested with `promtool` against `prometheus-alerts.test.yml`) cover unready `core`, database exhaustion/outage, stalled or dropping ingestion, refused push bursts, failed/lagging/silent monitors, full or crashing RADAR pools, disk pressure and failing WAL or `restic` backups. Alertmanager sends firing and resolved notifications to `operator_alert_recipients` (default `superuser_mail`) over the stack's configured SMTP relay.

Because Prometheus and Alertmanager run inside the cluster they monitor, maintain an external uptime probe for whole-cluster or `observability_data_node` outages.

## Grafana dashboards

Five provisioned dashboards under the **Aberration** folder share `stack`, `worker` and time-range variables:

| Dashboard | Purpose |
| --- | --- |
| **01 · Operations overview** | Default home (1-minute auto-refresh): worker canary delivery, silent-worker detection, application error volume and RADAR failure signals. |
| **02 · Collection & persistence** | MQTT/HTTP source interruptions, push backpressure, writer retries, slow-write warnings and PostgreSQL/schema errors. |
| **03 · RADAR** | Monitor lifecycle transitions, child failures, memory/throughput summaries and coverage gaps, filterable by monitor or run ID. |
| **04 · HTTP & access** | Unhandled HTTP exceptions, throttled authentication/rate-limit warnings and email notification failures. (Routine `2xx` access logs are disabled in production.) |
| **05 · Log investigation** | Raw log browser with **Service**, **Worker**, **Level** and case-insensitive literal **Contains** search (safe with quotes, backticks and punctuation without writing raw LogQL). |

### Modifying provisioned dashboards

Dashboards are generated from Python definitions under `infra/grafana/` and mounted into Grafana as content-hashed immutable Swarm configs (UI edits are disabled):

```sh
python3 infra/scripts/build_grafana_dashboards.py
python3 infra/scripts/build_grafana_dashboards.py --check
make check-infra
```

Updating a dashboard replaces only the Grafana container without restarting Loki or Alloy.

## Standalone deployment and pause commands

Application releases reconcile observability *after* the main release maintenance fence closes, so a Loki or Grafana failure never blocks or rolls back an application deployment. You can also manage observability independently from an operator checkout:

```sh
make -C infra deploy-observability-prod
make -C infra check-observability-prod
make -C infra pause-observability-prod
```

`pause-observability-prod` removes global worker agents and scales stateful observability tasks to zero while retaining all stored logs, metrics and dashboard preferences on `/srv/offkey-observability`.
