---
description: "Run an isolated, public, read-only Aberration installation fed by public MQTT telemetry with normal administrator access."
---

# Public demo

Operate an isolated, read-only public Aberration stack (`demo.aberration.app`) backed by live public MQTT feeds.

The demo runs the standard frontend, `core`, `mqtt-radar`, `forecast` and TimescaleDB images with `DEMO_MODE=true`. Visitors open **Demo** from the landing page without signing in and can explore **Sources**, **Monitoring**, **Reporting** and **Designs** (component graphs and frozen datasets) read-only. Administrators sign in via **Demo → Admin sign in** with full permissions to curate sources, monitors and showcase datasets.

!!! warning
    Never enable `DEMO_MODE` on an installation holding private data. Enabling it exposes the installation's catalogue, telemetry, monitors, evidence, saved graphs, agent proposals and Dojo datasets to unauthenticated visitors. Always isolate the demo on its own hostname, database, networks and secrets.

## Cloudflare Managed Challenge gate

To keep automated scrapers from exhausting public query budgets, `demo.aberration.app` sits behind a Cloudflare WAF custom rule (**Demo entry verification**):

- **Expression:** `(http.host eq "demo.aberration.app")` (covering both HTML routes and `/api`—never exempt `/api`).
- **Action:** **Managed Challenge**.

Once a visitor passes the check, Cloudflare's clearance cookie authorizes background API polling for the zone's **Challenge Passage** TTL (30 minutes by default; raise to `1 day` under **Security → Settings** for smoother long-lived tabs). When clearance expires on an open tab, the web app halts background polling and offers **Reload page** / **Verify browser** so a top-level navigation can renew the cookie while preserving the active URL and any administrator login.

The demo inventory sets `release_public_challenge_urls`: post-deploy verification requires external unauthenticated probes to receive `HTTP 403` with `cf-mitigated: challenge`, failing the check if the WAF rule is missing or misconfigured.

## Public MQTT feeds and relay

The default demo catalogue tracks two live stations (eight numeric readings sampled at 5-second intervals when fresh messages arrive) from Finland's open [Fintraffic Digitraffic MQTT feeds](https://www.digitraffic.fi/en/road-traffic/), attributed under **Demo → Data sources**:

| Feed | Readings |
| --- | --- |
| **Fintraffic road weather** | Air temperature, road surface temperature, mean wind speed and relative humidity at one station |
| **Fintraffic traffic counts** | Vehicles per hour and average speed in both directions (5-minute sliding windows) at one station |

A lightweight relay (`off_key_domain.demo.relay`) subscribes to the pinned upstream station topics over TLS, drops retained snapshots, duplicates, non-finite values and stale observations (`> 10 min` old or `> 10 s` in the future), and republishes onto clean internal topics consumed by `core`'s standard collector. Quiet or offline upstream stations stay quiet—no synthetic fallback data is invented.

Before launching or replacing a station in `demo_feed_selection`, probe live upstream freshness from the deployment network:

```sh
backend/.venv/bin/python -m off_key_domain.demo.probe --discover --seconds 20 > /tmp/demo-selection.json
backend/.venv/bin/python -m off_key_domain.demo.probe --selection /tmp/demo-selection.json --seconds 20
```

If you switch to a different station ID after launch, generate and import the updated catalogue document through **Settings → Catalogue** (new station IDs create distinct reading IDs rather than overwriting existing series history):

```sh
backend/.venv/bin/python -m off_key_domain.demo.relay --selection /tmp/demo-selection.json --catalogue > /tmp/demo-catalogue.json
```

## Deploy and activate

The demo deploys as stack `off-key-demo` from **Deploy Production** (`make deploy-demo REVISION=<40-char-SHA>`), sharing the Swarm cluster and management-tailnet runner while isolating its worker label (`offkey-demo=true`), Docker networks, database, vault (`OFFKEY_DEMO_VAULT`) and auto-deploy toggle (`DEMO_AUTO_DEPLOY_ENABLED`). Combined container memory limits fit within `8 GiB` (`2 GiB` reserved, enforced by `test_resource_budgets.py`), and demo failures never block or alert production releases.

1. **Inventory:** create the demo `hosts.yml` from `infra/ansible/inventories/demo/hosts.yml.example`, naming the Swarm manager and one worker labeled `docker node update --label-add offkey-demo=true <worker>`. Upload as `OFFKEY_DEMO_INVENTORY` (`make -C infra inventory-upload STACK=demo INVENTORY_FILE=<copy>`).
2. **Vault:** populate a dedicated `vault.yml` with unique database passwords, `JWT_SECRET`, a 32–72 byte server-only `demo_viewer_password`, broker TLS certificates, administrator email, SMTP credentials and a dedicated Cloudflare Tunnel token. Encrypt and upload as `OFFKEY_DEMO_VAULT` (`make -C infra vault-edit STACK=demo VAULT_FILE=<copy>`).
3. **Cloudflare Tunnel & WAF:** route `demo.aberration.app` to `http://traefik:80` on the demo tunnel (exposing only frontend and API, no admin proxies) and enable the Managed Challenge WAF rule above.
4. **Initial bootstrap deploy:** run **Deploy Production** on `main` with `stack: demo`, a CI-verified SHA, `action: deploy` and `bootstrap: true` (leave `bootstrap` unchecked on future releases).
5. **Accept admin invite & initialize viewer:** open the emailed invitation link on `demo.aberration.app` to set the administrator password, then dispatch **Deploy Production** once more with the same SHA, `stack: demo` and `action: initialize` (`bootstrap` unchecked, `reset_database` empty). Initialization provisions the server-side `demo-viewer` account, enables recording on the public feeds when the catalogue is empty, and seeds the **Pump power sample** Dojo dataset.
6. **Curate & verify:** sign in as administrator to start showcase monitors, then verify in a private signed-out browser window that live readings, charts and **Designs** load read-only and mutations are hidden/refused.
7. **Enable auto-deploy:** set `DEMO_AUTO_DEPLOY_ENABLED=true` in the `production` GitHub environment. (`sites/landing/build.py` links to `https://demo.aberration.app` by default; pass `--demo-url ""` to hide the header CTA if taking the demo offline.)

### Read-only security model

Guests never receive credentials or tokens for the internal `demo-viewer` account. Instead, the gateway validates that `demo-viewer` remains active with only `use_dojo` permission and serves an explicit allowlist of read-only endpoints under per-IP rate limits (`DEMO_GUEST_REQUESTS_PER_MINUTE`, default `600`). Catalogue revision history, credentials, member lists and all write operations are rejected, member emails in public metadata are anonymized as `"A member"`, alarm notification emails are suppressed, and telemetry defaults to a 14-day / 2 GB storage cap.

## Reset the demo database

To wipe `off-key-demo` completely (without a backup) and start clean, dispatch **Deploy Production** with `stack: demo`, the tested SHA, `action: deploy` and `reset_database: off-key-demo`, then repeat step 5 of [Deploy and activate](#deploy-and-activate) to accept the new administrator invitation and re-run `action: initialize`.

## Local demo rehearsal

Test demo mode locally in an isolated Compose project (never against your main `.env` database). Copy `.env.example` to `.env.demo`, set a random `DEMO_VIEWER_PASSWORD`, and run:

```sh
docker compose --project-name off-key-demo-local --env-file .env.demo \
  -f docker-compose.yml -f dev/demo/compose.yml up -d --build
docker compose --project-name off-key-demo-local --env-file .env.demo \
  -f docker-compose.yml -f dev/demo/compose.yml exec core \
  /app/bin/python -m aberration_core.bootstrap_admin --send-email
```

Accept the invitation in Mailpit (<http://127.0.0.1:8027>) on the local demo (<http://127.0.0.1:5174>), then initialize public access and sample data:

```sh
docker compose --project-name off-key-demo-local --env-file .env.demo \
  -f docker-compose.yml -f dev/demo/compose.yml exec core \
  /app/bin/python -m aberration_core.bootstrap_demo
```
