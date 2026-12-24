# Single organization

One Aberration installation serves a single organization.

All active members share the same catalogue sources (MQTT brokers, HTTP APIs and push endpoints), recorded telemetry, component library, saved graphs, monitors, Dojo datasets and alarms. Pinned items and agent chat threads belong to the signed-in member. Deploy separate installations with separate databases and credentials when isolating distinct organizations.

## Roles and membership

Every active member can read the shared workspace (reading Dojo datasets requires **Use Designs**) and manage their own pinned shortcuts. Write capabilities are governed by role permissions:

| Permission | Scope |
| --- | --- |
| **Manage sources** (`manage_sources`) | Source catalogue, auto-discovery, encrypted source credentials, push tokens, recording policies and live previews. |
| **Manage monitors** (`manage_monitors`) | Component builds and reviews, saved graphs, monitor creation/stopping and agent chats. |
| **Manage alarms** (`manage_alarms`) | Manual alarm creation and confirmed alarm deletion. |
| **Use Designs** (`use_dojo`) | Dojo dataset creation, CSV import/export, fault injection and ground-truth labelling. |
| **Manage members** (`manage_members`) | Member invitations, account activation/removal, custom roles, agent keys and component promotion policies. |

Two roles are built in and cannot be deleted:

- **Administrator** (`admin`) permanently holds every permission, including permissions introduced in future releases, and cannot be edited.
- **Member** (`user`) is the default role assigned on invitations unless another role is chosen.

Under **Settings → Account**:

- **Signed in** displays your email, active role and effective permissions.
- **Roles** lets member managers create, edit and delete custom roles (a role cannot be deleted while assigned to any member). Role edits take effect on each holder's next API request. Because anyone holding **Manage members** can assign any role—including **Administrator**—grant it deliberately.
- **Members** manages invitations (valid for 48 hours; resending invalidates the prior link), role changes, account disabling and permanent removal:
  - **Disabling** an account revokes active sessions immediately while preserving the account record.
  - **Removing** a disabled account permanently deletes the user row, pinned shortcuts, private chats and remembered sessions while retaining shared catalogue items, telemetry, monitors, components and audit attribution. Active accounts must be disabled before removal, and a removed person requires a fresh invitation to rejoin.
  - The server serializes membership mutations under a transaction lock and rejects any change that would leave the installation without at least one active, verified member holding **Manage members**.

## Agents

An agent is an automated client authenticating with a bearer key (`offkey_…`) over the HTTP API, MCP (`/v1/mcp`) or the typed SDKs. Under **Settings → Account → Agents**, member managers create named keys, inspect their trailing hint, adjust their monitor-start grant or revoke them. Only a SHA-256 digest of each key is stored, so lost keys are replaced rather than recovered.

Agent keys hold no member role. Instead, every API route is closed to agent keys by default unless explicitly marked open:

- **All keys** can read devices, readings, profiles, measurements, monitors, evidence, alarms, component library versions, saved graphs and Dojo datasets (excluding [hidden holdout labels](user-guide/dojo.md#holdout-labels-for-agent-evaluation)); compile and replay custom WebAssembly components and multi-node graphs; propose pending dataset labels; request component reviews; and reply to conversations assigned to their key.
- **Monitor startup rights** are set per key:
  - `nothing` (**Proposes only**): cannot start or stop monitors; shares tested graphs in Chat or **Saved graphs** for a member to launch.
  - `shadow` (**Starts in shadow**): may start shadow monitors (which score live data and store muted evidence without raising alarms) and may stop shadow monitors started by the **same key**, providing a mandatory note.
  - `live` (**Starts live**): may start shadow or live monitors (subject to component `live` review approval and exclusive reading claims) and may stop shadow monitors started by the same key.
- **Hard restrictions:** no agent key can stop, rename, replace or delete a live monitor, approve component promotion reviews, delete saved graphs, or modify sources, credentials, push tokens, confirmed dataset labels, alarms, members, roles or keys.

Revoking a key blocks its next request while leaving monitors it previously started running. Key lifecycle changes and agent monitor starts/stops are recorded in audit and monitor history.

## Installation and administrator bootstrap

1. **Generate secrets:** configure a unique `JWT_SECRET` (and `RADAR_CHECKPOINT_SECRET` outside local development) of at least 32 random characters via `openssl rand -hex 32`. Keep application signing secrets distinct from database and broker passwords.
2. **Configure external URL and SMTP:** set `FRONTEND_BASE_URL` to the public dashboard origin and configure authenticated TLS SMTP (`VALIDATE_CERTS=True`) so invitation, password-reset and anomaly-alert emails deliver reliably. (For Resend, set `SMTP_SERVER=smtp.resend.com`, `SMTP_PORT=587`, `EMAIL_USERNAME=resend`, `EMAIL_PASSWORD=<api-key>`, `MAIL_STARTTLS=True`, `MAIL_SSL_TLS=False`, `USE_CREDENTIALS=True`, `VALIDATE_CERTS=True` and `EMAIL_FROM` on your verified domain; see [Production releases](operations/production.md#credentials-ingress-and-certificates).)
3. **Initialize or migrate the database:** fresh databases are bootstrapped automatically by `core` from the ORM models (recording the baseline in `off_key_schema_migrations`). On existing databases, apply migrations with writers paused via `python -m aberration_core --role migrate` (handled automatically by appliance startup and production release playbooks). Rolling back across a schema migration requires restoring a pre-upgrade database backup.
4. **Bootstrap the first administrator:**

   ```sh
   docker compose exec -T core /app/bin/python -m aberration_core.bootstrap_admin --send-email
   ```

   This emails a one-time invitation to `SUPERUSER_MAIL` without printing the raw token to stdout (there is no default administrator password). Pass `--resend` to replace a pending link after an SMTP failure. Omitting `--send-email` prints the one-time invitation URL directly to the console for initial local or air-gapped setup—treat that printed URL as a secret, and note that console mode refuses to mint a link once an active administrator already exists.

### Credentials and sessions

- Passwords require at least **12 characters** and at most **72 UTF-8 bytes**.
- Invitation links expire after **48 hours**; password-reset links expire after **30 minutes**. Only token hashes are stored, and single use clears the token immediately.
- Email addresses match case-insensitively and normalize to lowercase.
- Disabling an account or resetting a password increments the account's session version and clears all remembered sessions immediately.
- Standard sessions keep the JWT access token in page memory and an `HttpOnly` refresh cookie for 12 hours (**Remember this device** extends the cookie to 30 days). Refresh secrets rotate once per day; presenting a superseded secret after a brief grace window terminates the entire session family.

## Operating boundary and rate limiting

- **Network isolation:** expose only the HTTPS frontend/API ingress to users. Keep TimescaleDB, `forecast`, `mqtt-radar`, SMTP relays and upstream private brokers on internal or VPN networks.
- **Least-privilege database roles:** `database-roles` provisions `aberration_core` (schema owner, non-superuser) and `aberration_radar` (table data access only; blocked from reading `users`, `remembered_sessions`, `agents`, `source_credentials` and `ingest_tokens`). The frontend container receives zero backend secrets.
- **Proxy-aware rate limiting:** authentication and API rate limits key on the client IP address. The gateway honours `X-Forwarded-For` only when the immediate TCP peer belongs to `TRUSTED_PROXY_CIDRS` (loopback and private RFC 1918 / CGNAT ranges by default), selecting the nearest untrusted hop so clients cannot spoof headers to evade limits. Sign-in and password-reset endpoints combine per-IP and per-account budgets so an attacker cannot lock out another member's email address. Rate-limit state lives in process memory; run a single `api`-role `core` replica unless an external edge rate limiter fronts multiple replicas.
