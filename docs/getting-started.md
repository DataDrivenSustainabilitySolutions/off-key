# Getting started

From a fresh clone to a running local stack and a first sign-in.

## Requirements

| | |
| --- | --- |
| Docker | Docker Engine with the Compose plugin, and at least 8 GB RAM. |
| Free ports | `5173`, `8000`, `8001`, `5432`, `1025`, `1883`, `1884`, `8025`, `8083`, `8084`, `8883`, `18083` |

## 1. Configure

```bash
cp .env.example .env
```

The template runs as it is on a development machine. Outside local development, replace every example credential, and at least:

| Variable | Value |
| --- | --- |
| `JWT_SECRET` | At least 32 random characters. |
| `SUPERUSER_MAIL` | The administrator's mailbox. |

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

[Environment variables](reference/environment-variables.md) lists every setting.

## 2. Start

```bash
docker compose up -d --build
```

## 3. Verify

```bash
docker compose ps
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

Health-checked services become `healthy` after their startup grace periods.

| Interface | URL |
| --- | --- |
| Web app | <http://localhost:5173> |
| Mailpit, for invitation and reset emails | <http://localhost:8025> |

## 4. Create the first user

```bash
docker compose exec -T core /app/bin/python -m aberration_core.bootstrap_admin
```

Open the printed invitation URL, choose a password and sign in. The account uses `SUPERUSER_MAIL`. Invite colleagues under **Settings → Account → Members**.

## 5. Stop or reset

```bash
docker compose down      # stop, keep data
docker compose down -v   # stop and delete data
```

!!! warning
    `docker compose down -v` deletes the local database and every other named volume of this Compose project.

## When something is wrong

| Symptom | Likely cause | First action |
| --- | --- | --- |
| Core keeps restarting | The database schema is not ready | Wait for startup, then read the `core` and `timescaledb` logs. |
| Invitation email is missing | Mailpit is not running | Check the `mailpit` service and open its UI. |
| Web app cannot reach the API | The Vite proxy target is wrong | Check `API_PROXY_TARGET` for the selected run mode. |
| A monitor cannot start | The local RADAR image is stale | `docker compose build mqtt-radar` after RADAR source or dependency changes. |

## Next

- Use the app: [Workspace](user-guide/workspace.md), [Sources](user-guide/sources.md), [Monitors](user-guide/monitoring.md).
- Understand it: [How it works](how-it-works.md).
- Change it: [Developer setup](development/setup.md).
