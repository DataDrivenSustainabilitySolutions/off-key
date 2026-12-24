# Deployment modes

Three supported ways to run Aberration: local Compose from source, the prebuilt self-hosted appliance, and production Docker Swarm.

| Mode | Best for | Compose / stack definition |
| --- | --- | --- |
| **1. Local Compose** | Day-to-day development and evaluation from a Git clone | `docker-compose.yml` + `docker-compose.override.yml` (or isolated `make local-up`) |
| **2. Self-hosted appliance** | Single-host deployments using published GHCR release images without a source checkout | `compose.appliance.yml` + `.env.appliance.example` |
| **3. Production Swarm** | Multi-node cluster with Cloudflare Tunnel ingress, observability and automated CD | `infra/stack/docker-compose.swarm.yml` + Ansible playbooks |

## 1. Local development (default)

```bash
cp .env.example .env
docker compose up -d --build
```

- Runs `core` (`aberration-core --role all`) on port `8000`, handling schema bootstrap, the `/v1` HTTP and MCP API, component sandbox replays, monitor orchestration and direct MQTT/HTTP/push collection.
- Runs `mqtt-radar` as a local RADAR worker pool supervising monitor child processes, alongside `timescaledb`, `frontend` (`:5173`), `mailpit` (`:8025`) and `source-broker` (`127.0.0.1:1884`).
- For an isolated production-target preview on separate ports (`127.0.0.1:5174`), see [Local deployment](../development/local-deployment.md).

## 2. Self-hosted appliance (4 containers)

For single-host self-hosting without building images from source, copy `compose.appliance.yml` and `.env.appliance.example` onto any Docker host with at least 8 GiB RAM:

```bash
cp .env.appliance.example .env
# Edit .env: set ABERRATION_TAG (for example 1.4.0), POSTGRES_PASSWORD,
# CORE_DATABASE_PASSWORD, RADAR_DATABASE_PASSWORD, JWT_SECRET,
# RADAR_CHECKPOINT_SECRET, and SUPERUSER_MAIL.
docker compose -f compose.appliance.yml up -d
docker compose -f compose.appliance.yml exec core /app/bin/python -m aberration_core.bootstrap_admin
```

Key characteristics:

- **Prebuilt, memory-budgeted containers:** runs `timescaledb` (pinned by image digest), `core`, `radar` and `frontend` (`127.0.0.1:8080` by default; place behind your reverse proxy or change `ABERRATION_BIND` / `ABERRATION_PORT`), plus a lightweight `backup` sidecar.
- **Least-privilege database roles:** a one-shot `database-roles` container initializes `aberration_core` and `aberration_radar` before `core` starts so application services never hold the PostgreSQL superuser password.
- **Zero-SMTP first boot:** `EMAIL_NOTIFICATIONS_ENABLED` defaults to `false` so you can bootstrap the first administrator via console URL without configuring an SMTP server up front. Enable `EMAIL_NOTIFICATIONS_ENABLED=true` with valid `SMTP_*`, `EMAIL_*` and `ANOMALY_ALERT_RECIPIENTS` values whenever email invitations and anomaly alerts are needed.
- **Encrypted UI source credentials:** set a 32-byte `CREDENTIAL_ENCRYPTION_KEY` in `.env` to store AES-256-GCM encrypted MQTT and HTTP credentials directly from **Settings → Catalogue → Source credentials**.
- **Stable workload runtime key:** pins `RADAR_POOL_RUNTIME` and `TACTIC_RADAR_IMAGE` to `appliance` so monitors remain claimable across `ABERRATION_TAG` version upgrades.
- **Optional model inference sidecar:** enable pretrained Timestral forecasting and multivariate window scoring with:
  ```bash
  FORECAST_API_URL=http://forecast:8020 docker compose -f compose.appliance.yml --profile forecast up -d
  ```
- **Automated daily physical backups:** the `backup` container runs `pg_basebackup` over the local Unix socket (with `network_mode: none`) every `BACKUP_INTERVAL_HOURS` (`24`) into `BACKUP_DIR` (`./backups`), retaining the newest `BACKUP_KEEP` (`7`) completed `YYYYMMDDTHHMMSSZ/` directories (`base.tar.gz` + `pg_wal.tar.gz`) and reporting unhealthy if no backup succeeds within twice the interval. Copy completed folders off the host regularly (for example `rsync --exclude '*.partial'`).

### Releases, upgrades and rollbacks

Each [GitHub Release](https://github.com/aberrated-systems/aberration/releases) `v<version>` publishes CI-verified container images tagged `<version>`, which GHCR retention never deletes.

To upgrade an appliance in place:

1. Stop the stack and archive a pre-upgrade copy of the data directory:

   ```bash
   docker compose -f compose.appliance.yml stop
   docker compose -f compose.appliance.yml run --rm --no-deps -v "$PWD:/backup" \
     --entrypoint tar timescaledb czf /backup/database-before-upgrade.tgz -C /var/lib/postgresql/data .
   ```

2. Update `compose.appliance.yml` from the target release tag, set `ABERRATION_TAG` in `.env`, pull and start:

   ```bash
   docker compose -f compose.appliance.yml pull
   docker compose -f compose.appliance.yml up -d
   ```

   `core` applies any pending SQL migrations automatically on startup, and monitors resume from their checkpoints under their existing IDs.

To roll back to the previous release, restore `compose.appliance.yml`, `ABERRATION_TAG` and the pre-upgrade database archive (since newer schema migrations are not backward-compatible with older binaries):

```bash
docker compose -f compose.appliance.yml stop
docker compose -f compose.appliance.yml run --rm --no-deps -v "$PWD:/backup" \
  --entrypoint sh timescaledb -c \
  'find /var/lib/postgresql/data -mindepth 1 -delete && tar xzf /backup/database-before-upgrade.tgz -C /var/lib/postgresql/data'
docker compose -f compose.appliance.yml up -d
```

Writes recorded after the pre-upgrade snapshot are discarded on rollback.

### Restore the appliance from a daily backup

Restoring replaces the database with the selected backup folder's state (preserving sessions active when that backup ran):

```bash
compose="docker compose -f compose.appliance.yml"
backup=backups/20261213T030000Z   # completed backup directory to restore
$compose stop
# Save current data aside until the restored stack is verified.
$compose run --rm --no-deps -v "$PWD/before-restore:/to" --entrypoint cp \
  timescaledb -a /var/lib/postgresql/data/. /to/
$compose run --rm --no-deps -v "$PWD/$backup:/restore:ro" --entrypoint sh \
  timescaledb -ec 'cd /var/lib/postgresql/data && find . -mindepth 1 -delete &&
    tar -xzf /restore/base.tar.gz && tar -xzf /restore/pg_wal.tar.gz -C pg_wal &&
    chown -R postgres:postgres . && chmod 700 .'
$compose up -d
```

Verify the application, then delete `before-restore/`. Always restore into the same PostgreSQL major version that produced the backup.

## 3. Production Swarm

Production runs on Docker Swarm under `infra/`, deployed via GitHub Actions and Ansible over an ephemeral management-tailnet connection after all `main` release checks pass. Every Swarm service declares explicit memory limits and reservations enforced by `infra/tests/test_resource_budgets.py`.

```bash
make check-infra                                  # validate Ansible roles and rendered Swarm specs
make deploy-prod REVISION=<full-tested-main-SHA>  # dispatch Deploy Production on GitHub
```

See [GitHub setup](github-setup.md), [Production releases](production.md) and [Recovery](recovery.md).

## Switching modes on a local machine

Stop the active Compose project before starting a different mode on the same host:

```bash
docker compose down
```

If stale container aliases persist on the bridge network, remove `off-key_app-network` after stopping containers (`docker network rm off-key_app-network || true`).

!!! warning
    `docker compose down -v` deletes local database volumes permanently. Run it only when you intend to wipe local data.

## Related pages

- [Getting started](../getting-started.md)
- [Environment variables](../reference/environment-variables.md)
- [Architecture](../development/architecture.md)
