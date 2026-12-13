# Deployment modes

This page documents the supported local and Swarm deployment patterns.

## When to use this page

Use this page when selecting or switching a run mode.

## 1. Local development — default

```bash
cp .env.example .env
docker compose up -d --build
```

Characteristics:

- Single `core` (`aberration-core`) service running `--role all` by default (schema bootstrap, HTTP/MCP API, control loops, and direct collection with no internal MQTT broker). Roles can be split via `--role api`, `--role control,ingest`, or one-shot `--role migrate`.
- A local `source-broker` (Mosquitto) for deterministic development.
- `mqtt-radar` runs as a worker pool; `core` schedules monitor workloads in `radar_workloads`.

Before creating a TACTIC-managed monitoring service for the first time, build its local image:

```bash
docker compose build mqtt-radar
```

## 2. Self-hosted appliance (4 containers)

For single-host self-hosting without a source build, use the standalone
`compose.appliance.yml` with `.env.appliance.example`:

```bash
cp .env.appliance.example .env
# Edit POSTGRES_PASSWORD, JWT_SECRET, RADAR_CHECKPOINT_SECRET, and SUPERUSER_MAIL.
docker compose -f compose.appliance.yml up -d
docker compose -f compose.appliance.yml exec core /app/bin/python -m aberration_core.bootstrap_admin
```

Characteristics:

- Pulls the published GHCR images (`off-key-core`, `off-key-mqtt-radar`, `off-key-frontend`) plus TimescaleDB PG15 — four memory-budgeted containers by default (fitting comfortably on an 8 GiB host).
- `radar` runs `RADAR_POOL_DOJO_WORKERS=1`, supervising an in-container Dojo replay worker so live monitors and Dojo experiments both work without an extra container.
- Foundation-model forecasting is opt-in via `FORECAST_API_URL=http://forecast:8020 docker compose -f compose.appliance.yml --profile forecast up -d`.
- A fifth, small `backup` container takes a physical backup of the database every
  `BACKUP_INTERVAL_HOURS` (24) into `BACKUP_DIR` (`./backups`) and keeps the newest
  `BACKUP_KEEP` (7). Each backup is a folder named by its UTC start time holding
  `base.tar.gz` and `pg_wal.tar.gz`; an unfinished one ends in `.partial`. The
  container turns unhealthy when no backup is newer than twice the interval.
  A backup on the same disk does not survive losing it: copy the finished folders
  to another machine, for example with a nightly `rsync --exclude '*.partial'`.

### Restore the appliance from a backup

Restoring replaces the whole database with the backup's state; everything newer
is lost. Members stay signed in with the sessions they had at backup time.

```bash
compose="docker compose -f compose.appliance.yml"
backup=backups/20261213T030000Z   # the folder to restore
$compose stop
# Keep the current data until the restore is checked.
$compose run --rm --no-deps -v "$PWD/before-restore:/to" --entrypoint cp \
  timescaledb -a /var/lib/postgresql/data/. /to/
$compose run --rm --no-deps -v "$PWD/$backup:/restore:ro" --entrypoint sh \
  timescaledb -ec 'cd /var/lib/postgresql/data && find . -mindepth 1 -delete &&
    tar -xzf /restore/base.tar.gz && tar -xzf /restore/pg_wal.tar.gz -C pg_wal &&
    chown -R postgres:postgres . && chmod 700 .'
$compose up -d
```

Check the application, then delete `before-restore`. Restore a backup only into
the same `POSTGRES_IMAGE` major version that took it.

## 3. Production Swarm

Production uses the single authoritative model under `infra/`, released through
GitHub Actions after all main checks pass. Every Swarm service defines explicit
memory limits and reservations (enforced by `infra/tests/test_resource_budgets.py`).
See [GitHub setup](github-setup.md), [Production releases](production.md), and
[Recovery](recovery.md).

```bash
make check-infra                                  # validate Ansible and the rendered stack
make deploy-prod REVISION=<full-tested-main-SHA>  # dispatch Deploy Production
```

## Safe mode switching

Stop the current mode before starting another:

```bash
docker compose down
```

If containers keep resolving stale names or networks after switching modes,
remove the shared network too:

```bash
docker network rm off-key_app-network || true
```

!!! warning
    `docker compose down -v` deletes local database volumes. Use it only when a clean, destructive reset is intended.

## Mode selection guidance

| Goal | Recommended mode |
| --- | --- |
| Day-to-day development | Local default (`docker-compose.yml`) |
| Single-host self-hosting | Self-hosted 4-container appliance (`compose.appliance.yml`) |
| Production cluster and external broker ingress | Integrated production Swarm (`infra/`) |

## Configuration reference

Use [Environment variables](../reference/environment-variables.md) for per-mode setup.

## Related pages

- [Getting started](../getting-started.md)
- [Architecture](../development/architecture.md)
- [Testing and debugging](../development/testing-debugging.md)
