# Getting started

Start a local Aberration stack from a fresh checkout and sign in as the first administrator.

For single-host self-hosting from prebuilt container images without building from source, use the four-container appliance in [Deployment modes](operations/deployment-modes.md#2-self-hosted-appliance-4-containers) instead.

## Requirements

| Requirement | Detail |
| --- | --- |
| Docker | Docker Engine with the Compose plugin, at least 8 GB RAM. |
| Free ports | `5173` (web app), `8000` (API), `5432` (PostgreSQL), `8025` and `1025` (Mailpit), `1884` (local MQTT fixture). |

## 1. Configure

```bash
cp .env.example .env
```

The template runs out of the box on a local development machine. Outside disposable local development, replace every placeholder credential—at minimum:

| Variable | Value |
| --- | --- |
| `JWT_SECRET` | At least 32 random characters. |
| `SUPERUSER_MAIL` | Email address for the initial administrator invitation. |

=== "Bash"

    ```bash
    openssl rand -hex 32
    ```

=== "PowerShell"

    ```powershell
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    [Convert]::ToHexString($bytes).ToLower()
    ```

See [Environment variables](reference/environment-variables.md) for every setting.

## 2. Start

```bash
docker compose up -d --build
```

## 3. Verify

```bash
docker compose ps
curl --fail http://localhost:8000/health
curl --fail http://localhost:8000/ready
```

Once `core` finishes initializing the database schema and background roles, `/ready` returns `200` and all services report `healthy`.

| Interface | URL |
| --- | --- |
| Web app | <http://localhost:5173> |
| Mailpit (captured invitation and reset emails) | <http://localhost:8025> |

## 4. Create the first administrator

```bash
docker compose exec -T core /app/bin/python -m aberration_core.bootstrap_admin
```

Open the printed one-time invitation URL, set a password of at least 12 characters, and sign in with `SUPERUSER_MAIL`. Invite additional members under **Settings → Account → Members**.

## 5. Stop or reset

```bash
docker compose down      # stop containers, preserve database volumes
docker compose down -v   # stop containers and delete local volumes
```

!!! warning
    `docker compose down -v` permanently deletes the local TimescaleDB database and all other named volumes in this Compose project.

## Troubleshooting

| Symptom | Likely cause | First action |
| --- | --- | --- |
| `core` keeps restarting | Database schema or login roles are not ready | Inspect `docker compose logs database-roles core timescaledb`. |
| Invitation email is missing | Mailpit is stopped or `--send-email` was not used | Run `bootstrap_admin` without `--send-email` to print the URL directly, or check `mailpit` at <http://localhost:8025>. |
| Web app cannot reach the API | Vite proxy target does not match the run mode | Check `API_PROXY_TARGET` (`http://core:8000` in Compose, `http://localhost:8000` when running Vite on the host). |
| Monitor stays pending or fails to start | `mqtt-radar` image is stale or stopped | Check `docker compose ps mqtt-radar` and rebuild with `docker compose build mqtt-radar` after RADAR or component changes. |

## Next steps

- Tour the interface: [Workspace](user-guide/workspace.md), [Sources](user-guide/sources.md), [Monitors](user-guide/monitoring.md).
- Understand the system architecture: [How it works](how-it-works.md).
- Set up a contributor workflow: [Developer setup](development/setup.md).
