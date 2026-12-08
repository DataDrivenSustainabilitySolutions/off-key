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

## 2. Production Swarm

Production uses the single authoritative model under `infra/`, released through
GitHub Actions after all main checks pass. See [GitHub setup](github-setup.md),
[Production releases](production.md), and [Recovery](recovery.md).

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
| Day-to-day development | Local default |
| Production and external broker ingress | Integrated production Swarm |

## Configuration reference

Use [Environment variables](../reference/environment-variables.md) for per-mode setup.

## Related pages

- [Getting started](../getting-started.md)
- [Architecture](../development/architecture.md)
- [Testing and debugging](../development/testing-debugging.md)
