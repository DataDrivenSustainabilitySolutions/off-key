# Local deployment

Build and run the current checkout as an isolated local stack using production Dockerfiles, compiled frontend assets and independent ports.

Each checkout receives its own Compose project name, image tags, database volume and Mailpit storage in `dev/local/`, binding published ports exclusively to `127.0.0.1` so multiple branches can run side by side without clashing with the default `docker-compose.yml` stack.

## Start

Requires Docker with Compose 2.24.4+ and Python 3.12+. From the repository root:

```sh
make local-init
make local-up
make local-bootstrap-admin
```

- `local-init` writes `dev/local/.env` (Git-ignored) with fresh random secrets. Re-running `local-init` preserves existing credentials and ports.
- `local-up` builds the production `frontend`, `core` and `mqtt-radar` images (skipping `docker-compose.override.yml`), waits for health checks, and persists Mailpit messages across restarts.
- If a Docker credential helper stalls while pulling public base images, pass `make local-up LOCAL_ARGS=--public-images` to use a temporary anonymous Docker config for public pulls without altering your saved credentials.

| Service | Default loopback address |
| --- | --- |
| Web app | <http://127.0.0.1:5174> |
| Sources catalogue | <http://127.0.0.1:5174/sources> |
| Core liveness & readiness | <http://127.0.0.1:8002/health>, <http://127.0.0.1:8002/ready> |
| Mailpit (captured emails) | <http://127.0.0.1:8026> |
| TimescaleDB | `127.0.0.1:5433` |
| Local source MQTT broker | `127.0.0.1:1886` |

Open Mailpit at <http://127.0.0.1:8026>, follow the invitation link for `admin@example.com`, set a password and sign in (`make local-bootstrap-admin LOCAL_ARGS=--resend` replaces an expired pending link). On loopback addresses, the local build also accepts `admin` in the **Email** field as a shorthand for `SUPERUSER_MAIL`; production builds disable this alias.

To customize the project name or host ports on first initialization:

```sh
python3 dev/local/run.py init --project offkey-my-branch --frontend-port 5180 --api-port 8012
```

## Multi-broker MQTT and HTTP fixture

Start the opt-in synthetic telemetry topology (six isolated Mosquitto brokers, a deterministic multi-rate publisher and a polled HTTP API):

```sh
python3 dev/local/run.py up --broker-fixture
```

Then import `dev/local/broker-system.json` under **Settings → Catalogue** (exporting any existing catalogue you want to keep first). The fixture defines three shared brokers and three single-device brokers totaling 39 devices, 183 MQTT topics and 300 readings—including high-density multi-category topics on **Station 01** and three-phase circuit channels on **Main power meter**—publishing ~40 messages/second across 0.8–24 s cadences with recording initially **Off**.

If your `dev/local/.env` predates the fixture allowlist, include these hostnames in `SYSTEM_LIVE_ALLOWED_HOSTS`:

```text
fixture-broker-campus
fixture-broker-production
fixture-broker-greenhouse
fixture-broker-meter
fixture-broker-weather
fixture-broker-pump
```

### Fixture HTTP API

The `--broker-fixture` profile also starts `fixture-api` (`http://fixture-api:8080`, pre-allowed in `SYSTEM_HTTP_ALLOWED_ORIGINS`). Add an **HTTP API** source on **Sources** with host `fixture-api`, port `8080` and scheme `HTTP` to test polling and timestamp deduplication:

| Request path | Payload field | Value type | Behavior |
| --- | --- | --- | --- |
| `/v1/stations/roof/latest` | `/temperature` | Number | Updates every 15 s; set **Source timestamp** to `/observed_at` to deduplicate faster polls. |
| `/v1/stations/roof/latest` | `/humidity` | Number | Numeric value encoded as a JSON string. |
| `/v1/stations/roof/latest` | `/wind/gusting` | Boolean | Latest-state boolean reading. |
| `/v1/stations/roof/latest` | `/sky` | Text | Latest-state text reading. |
| `/v1/meters/main` | `/power_kw` | Number | No source timestamp; every poll records a sample. |

If you edit `dev/local/broker_fixture.py`, regenerate and verify the tracked catalogue JSON with `--write-catalog` and `--check-catalog`.

## Testing external or simulated sources

### Allowlisting external MQTT or HTTP endpoints

Edit `dev/local/.env` before running `make local-up`:

```dotenv
SYSTEM_LIVE_ENABLED=true
SYSTEM_LIVE_ALLOWED_HOSTS='["mqtt.example.com"]'
SYSTEM_LIVE_CREDENTIALS='{"credentials/weather":{"username":"reader","password":"replace-locally"}}'
SYSTEM_HTTP_ALLOWED_ORIGINS='["http://fixture-api:8080","https://api.example.com"]'
SYSTEM_HTTP_CREDENTIALS='{"credentials/api":{"token":"replace-locally"}}'
```

Alternatively, configure encrypted logins in the UI under **Settings → Catalogue → Source credentials** after setting `CREDENTIAL_ENCRYPTION_KEY`.

### Simulating an exported catalogue offline

To replay synthetic traffic shaped like a real exported `aberration-system` JSON file without contacting upstream brokers:

```sh
python3 dev/local/catalog_fixture.py generate --catalog /path/to/exported-system.json
```

The generated overlay stays in Git-ignored `dev/local/state/`. Set `LOCAL_CATALOG_FIXTURE_ENABLED=true`, `SYSTEM_LIVE_DATA_SOURCE=simulated` and `LOCAL_LIVE_TAILNET_ENABLED=false` in `dev/local/.env`, add the catalogue's broker hostnames to `SYSTEM_LIVE_ALLOWED_HOSTS`, and run `make local-up`. Each distinct hostname runs as an internal Mosquitto container (up to 128 brokers and 4,096 readings on TCP port 1883), labeled **Simulated data** in the UI.

### Broker routes and isolated Tailscale sidecar

`SYSTEM_BROKER_ROUTES` maps hostnames or domain suffixes through a SOCKS5 proxy with optional MQTT credentials and TLS enforcement (see [Broker routes](../operations/system-collection.md#broker-routes)). Locally, `source-broker` routes through the `broker-route` development proxy on port `1055`.

To reach private tailnet brokers without sharing your host machine's VPN session or production node identity, enable `dev/local/compose.live-tailnet.yml` in `dev/local/.env`:

```dotenv
LOCAL_LIVE_TAILNET_ENABLED=true
LOCAL_LIVE_TAILNET_LOGIN_SERVER=https://vpn.example.com
LOCAL_LIVE_TAILNET_HOSTNAME=aberration-local-dev
SYSTEM_LIVE_ALLOWED_HOSTS='["sensor.example.ts.net"]'
SYSTEM_LIVE_SOCKS_PROXIES='{"sensor.example.ts.net":{"host":"live-tailnet","port":1055}}'
```

Start the stack and run `python3 dev/local/run.py tailnet-login` once to register the ephemeral development node. Never mount or copy production `tailscaled.state` files into a local checkout.

## Model inference service (`--forecast`)

```sh
make local-up LOCAL_ARGS=--forecast
```

Builds and starts the [Forecast and model inference service](../operations/forecast-service.md) (`http://forecast:8020`) and wires `FORECAST_API_URL` into `core` and `mqtt-radar`, enabling `timestral-forecaster@0.1.0` and `window-scorer@0.1.0` in Composer, server replays and live monitors. Checkpoint weights cache in the project's `forecast_models` volume on first download from Hugging Face.

## Day-to-day commands

```sh
make local-status
make local-logs LOCAL_ARGS="core"
make local-up      # rebuild and apply local changes
make local-stop    # stop containers, preserve database and volumes
```

Note that `local-up` sets `TACTIC_RADAR_WORKLOAD_LIFECYCLE=persistent`, so active monitors resume automatically across `local-stop` and `local-up`. If a local branch changes the database schema incompatibly before a migration exists, stop the stack and remove the project's `postgres_data` Docker volume to re-initialize cleanly from the ORM models.
