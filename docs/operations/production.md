# Production releases

How a verified commit on `main` is promoted and deployed to the production Docker Swarm stack.

Production runs Docker Swarm from `infra/` with no separate staging cluster; instead, every runtime push to `main` is rehearsed end-to-end on two disposable Swarm clusters in CI before `deploy-production.yml` touches real hosts. Complete [GitHub setup](github-setup.md) before running the first release.

## Release sequence

1. **Same-commit CI gate:** the latest attempt of the `main` push `CI` workflow for the target 40-character SHA must succeed ([Contributing and CI](../development/contributing-ci.md#current-automated-checks)).
2. **Ephemeral tailnet & SSH:** a single serialized GitHub `production` job joins the management tailnet ephemerally and connects over strict host-key-verified SSH. Superseded automatic candidates exit before connecting.
3. **Runtime diff check:** for automatic runs, each enabled stack (`off-key` and `off-key-demo`) compares runtime paths—including `backend/`, `frontend/`, `components/` (host and shipped `.wasm` artifacts) and `infra/`—against its own last verified `release.json`. Commits confined to Cloudflare Pages sites (`docs/`, `sites/`), root Markdown or tests skip Swarm deployment without stranding earlier pending runtime changes.
4. **Provenance verification:** deployment consumes the exact GHCR image digests recorded in that SHA's 90-day `production-release` CI artifact and verifies each image's OCI revision label against its computed source revision.
5. **Maintenance fence:** a durable `deployment_maintenance` database singleton and `release-maintenance.json` marker fence catalogue edits and monitor lifecycle mutations (returning `HTTP 503` on fenced writes).
6. **Quiesce, backup and migrate:** when SQL migrations or full writer updates run, `core` and `mqtt-radar` scale down (and all retiring tasks must reach terminal state) while Traefik and `frontend` stay up and Cloudflare Pages continues serving `aberration.app` and `docs.aberration.app`. A custom-format PostgreSQL dump is created and verified privately on the database node (`/opt/stacks/off-key/.backup/releases/<SHA>/database.dump`), then pending migrations and checksum ledger rows commit atomically under a PostgreSQL advisory lock (`core` runs in Swarm with `--schema verify`).
7. **Monitor restart:** active monitor configurations and checkpoints are preserved; monitors restart on the target `mqtt-radar` image under their existing UUIDs and resume from their signed checkpoints (honoring any user stop requested prior to the window).
8. **Post-deploy verification:** `infra/scripts/check_application.py` verifies service convergence, image digests, `/ready` and `/ready/schema`, collector/catalogue revisions, restarted worker heartbeats, `forecast` liveness and public HTTPS routes. Monitors waiting on quiet upstream sources remain valid; unreachable external customer brokers are reported without failing the release (missing operator route/credential configuration still fails). Only after every check passes is maintenance closed and `release.json` updated. An interrupted release blocks newer SHAs until resolved via [Recovery](recovery.md).
9. **First-admin bootstrap:** `bootstrap_admin --send-email` runs idempotently after maintenance closes, preserving existing administrators and valid pending invitations.

### Zero-downtime frontend-only cutovers

When a commit changes only frontend assets—with identical backend/worker image digests, identical rendered Swarm configs and an intact `verified-deployment.json` baseline—the playbook takes a brief configuration fence and updates only `off-key_frontend` while `core`, `mqtt-radar` monitors and telemetry collection continue uninterrupted. Any baseline mismatch falls back automatically to the full cutover sequence above.

### Dispatching and failure reporting

Trigger a manual release of any CI-verified `main` SHA with:

```bash
make deploy-prod REVISION=<40-char-SHA>
```

Pass `BOOTSTRAP=true` only on the initial cluster cutover.

To prevent secret leakage in public CI logs, Ansible output is captured in temporary files deleted on job exit. Failed runs print only failing Ansible task names (`infra/scripts/failed_tasks.py`), readiness check identifiers (such as `ingress heartbeat`) and task duration summaries (`infra/scripts/task_timings.py`). Full root-only logs are retained on the Swarm manager under `<stack_dir>/release-logs/` (newest 20 releases).

Whenever a release fails or is refused, the workflow opens or updates the GitHub issue **Production release needs attention** mentioning the actor and retry command, and closes it automatically on the next successful release of that stack.

## Schema baseline and database reset

Empty databases bootstrap directly from the current ORM models and record `000_baseline.sql` in `off_key_schema_migrations`, applying subsequent numbered SQL migrations on later upgrades. Databases created prior to the schema baseline are refused during preflight before any writer stops.

To wipe and re-initialize a stack's database from scratch, pass the stack name explicitly in `RESET_DATABASE`:

```sh
make deploy-prod REVISION=<40-char-SHA> RESET_DATABASE=off-key
```

(Or enter `off-key` in the `reset_database` input of **Deploy Production**; use `off-key-demo` with `stack=demo` for the [public demo](public-demo.md#reset-the-demo-database).)

!!! warning
    `RESET_DATABASE` drops and recreates the database **without taking a backup first**. Every account, source, credential, component, saved graph, dataset, monitor, reading and alarm is permanently erased, and a fresh administrator invitation is emailed at the end of the run.

## Pre-release CI rehearsals

Before any `main` commit becomes eligible for `deploy-production.yml`, two parallel `deployment-smoke` jobs test the exact published GHCR image digests on disposable Swarm clusters:

- **`rehearsal`:** seeds custom roles, sessions, invitations, pinned items, manual alarms, catalogue sources, live MQTT telemetry and a running monitor; executes a real database backup and restore; and redeploys the release over restored state while asserting single-worker monitor resumption.
- **`browser`:** performs a live frontend-only image cutover forward and back while ingestion and a monitor run, then executes the production Playwright E2E suite.

## Node provisioning and Docker Engine pin

For initial host provisioning or Docker Engine upgrades from a trusted operator machine with local inventory and vault files:

```bash
make -C infra provision-prod REVISION=<40-char-SHA> BOOTSTRAP=true
```

- Every inventory must contain **exactly one** Swarm manager.
- If `broker_route_enabled` is true, the pre-seeded Tailscale state must exist on the manager's NFS export (restricted to backend management-tailnet `/32` IPs) or be seeded from `broker_route_seed_dir`, with `broker_route_mqtt_username` / `broker_route_mqtt_password` (or `broker_route_anonymous: true`) in the vault.
- Provisioning installs the pinned `docker_engine_version` (`infra/ansible/roles/docker_install/defaults/main.yml`, Docker 29+, matching CI's Swarm runners and avoiding Docker 28 swarmkit task-reaping crashes). Automatic deployments never restart or upgrade the Docker daemon; run `provision-prod` during a planned maintenance window when bumping the engine pin.

## Image retention

Releases publish four GHCR images (`off-key-core`, `off-key-mqtt-radar`, `off-key-frontend`, `off-key-forecast`) plus provenance attestations. After CI passes on `main`, automatic promotion updates `latest` tags once the manifest is verified. Always deploy via `REVISION` manifests rather than mutable `latest` tags.

- **Swarm nodes:** after a release succeeds, `deploy.yml` removes application images on each node that are no longer referenced by `release.json` or active Swarm services (avoiding `docker image prune`, which would strip digest-pulled runtime images). Cleanup warnings never fail an already-verified release.
- **GHCR:** the weekly `GHCR Retention` workflow preserves the newest 20 releases of each image, `latest`, all semantic version tags (such as `1.4.0`), digests pinned in `release.yml` and their attestations. Set repository variable `GHCR_RETENTION_ENABLED=true` to switch from dry-run listing to deletion (or trigger a one-off manual run with `delete`). Keep enough history to cover the oldest SHA you might roll back to.

## Credentials, ingress and certificates

- **Ansible Vault:** all production secrets live in the encrypted vault (`vault.yml.example` documents every required variable). If a new release introduces a required vault variable missing from `OFFKEY_PROD_VAULT`, preflight aborts before modifying the cluster and names the missing variable in the failed task title. Add it with `make -C infra vault-edit STACK=prod VAULT_FILE=<local-copy>`, then re-dispatch the same SHA.
- **Cloudflare Tunnel & oauth2-proxy:** `cloudflared` routes public HTTPS hostnames (`dashboard`, `grafana`, `traefik`, and `demo` on the demo stack) to internal `http://traefik:80` using a versioned Swarm secret token. `oauth2-proxy` gates Grafana and Traefik dashboards behind the allowed GitHub organization/user list (`12h` `SameSite=Lax` cookie, re-validated hourly against GitHub; rotate `oauth2_cookie_secret` to revoke all operator sessions immediately). Never route Cloudflare directly to Grafana, as Grafana relies on Traefik's authenticated identity header.
- **Email:** production uses authenticated TLS SMTP (Resend) with `email_password` in the vault. Use `make -C infra invite-admin-prod` from an operator checkout if you need to explicitly re-send the initial administrator invitation.

## Documentation hosting

Both `https://aberration.app` and `https://docs.aberration.app` run as static Cloudflare Pages projects outside Docker Swarm, built and deployed by `.github/workflows/deploy-sites.yml` whenever `main` modifies `sites/**`, `docs/**`, `assets/landing/**`, `assets/brand/**`, `zensical.toml` or `requirements-docs.txt`:

- **Landing page (`sites/landing/build.py` → `aberration-landing`):** outputs `index.html`, `index.md`, `llms.txt`, WebP/JPEG assets, CSP `_headers`, legacy `/login` → `dashboard.aberration.app/login` `_redirects`, and a Pages Function (`functions/index.js`) negotiating `/index.md` on `Accept: text/markdown`.
- **Documentation (`sites/docs/build.py` → `aberration-docs`):** runs `zensical build --clean --strict`, generates `llms.txt`, `llms-full.txt` and side-by-side `*.md` sources via `dev/docs/llms.py`, and writes `_headers`.

Preview documentation locally at any time with `zensical serve`.

## Logs and Grafana

When `observability_enabled` is active, Alloy tails Aberration container logs on every worker (via a read-only Unix socket Docker API proxy) into Loki, while Prometheus scrapes `core`, `mqtt-radar` and node exporters on internal port `9464`. Loki, Prometheus, Alertmanager and Grafana run on the dedicated `observability_data_node` with 7-day log retention on a bounded 20 GiB filesystem; see [Worker observability](observability.md).

At `https://grafana.aberration.app` (under the **Aberration** folder):

- Start with **01 · Operations overview** to check worker log-canary health, error rates and RADAR failure signals.
- Open **05 · Log investigation** to filter retained JSON logs by **Service**, **Worker**, **Level** and case-insensitive **Contains** substrings.
- Browser API errors display a correlation reference such as `(reference 4f1c…)`; search `{service=~".+"} |= "4f1c…"` to pull every log line for that request, or query a specific monitor in Explore:

  ```logql
  {service=~".+"} | json | extra_service_id="<monitor-id>"
  ```
