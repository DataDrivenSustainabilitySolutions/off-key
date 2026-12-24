# Testing and debugging

Run unit, contract, component and integration suites locally, check runtime health probes and diagnose common failures.

## Test suites

### Unified fast check (`make check`)

Before pushing any branch, run:

```bash
make check                 # runs fast CI suites for paths changed since origin/main
make check ARGS=--all      # runs backend, components, frontend and static checks
make check ARGS=--browser  # includes route-mocked Playwright journeys in Docker
```

### Backend (`backend/`)

```bash
uv run --project backend ruff check .
uv run --project backend ty check --project backend
uv run --project backend python backend/scripts/generate_pipeline_types.py --check
uv run --project backend python -m pytest -q
```

- Pass `-m "not slow"` to `pytest` for a faster edit-test loop; CI always runs slow tests.
- Pass `--cov` for branch coverage across workspace packages (configured in `.coveragerc`).
- Tests are organized under `backend/tests/` by domain (`core`, `core_runtime`, `database`, `collection`, `collection_integration`, `gateway`, `tactic`, `radar`, `pipelines`, `forecast`, `demo`, `simulator` and `contracts`), with shared fixtures in `backend/tests/support/`. Test modules never import one another.

### WebAssembly components (`components/`)

```bash
python3 dev/check.py --components
```

This runs `cargo fmt --check`, `cargo clippy` (native and `wasm32-unknown-unknown`), `cargo test --workspace`, `./components/component check` (replaying single-component, multi-node graph and mid-stream keyframe fixtures under Wasmtime), and `python3 components/fixtures/composer.py --check` (verifying that `components/release/*.wasm` and browser `jco` builds match Rust sources byte-for-byte).

To verify bit-exact output parity between Chromium, Node.js and Wasmtime directly:

```bash
cd components/browser && npm ci && node compare.mjs zscore-rule ../fixtures/readings.csv '{"size": 30}'
```

### Frontend and TypeScript SDK (`frontend/`)

```bash
python3 dev/journey_text.py
npm --prefix frontend run lint
npm --prefix frontend run knip
npm --prefix frontend test
npm --prefix frontend run build
node --test backend/libs/sdk/typescript/aberration.test.ts
```

`npm --prefix frontend run build` type-checks the React app, Node scripts, Vitest unit tests and Playwright specs before bundling. `dev/journey_text.py` fails fast if a frontend change removes UI copy that an E2E journey selector still references.

Browser E2E commands:

| Command | Scope | Prerequisites |
| --- | --- | --- |
| `make check ARGS=--browser` | Route-mocked journeys in the pinned Playwright container | Local Docker daemon |
| `npm --prefix frontend run test:e2e:mocked` | Route-mocked journeys on the host | Built/running frontend |
| `npm --prefix frontend run test:e2e` | Full browser journeys | Running Compose stack + bootstrap invitation (`E2E_BOOTSTRAP_URL`) |
| `npm --prefix frontend run test:e2e:production` | Production Swarm journeys | Running stack + operator session (`MAILPIT_BASE_URL` for mail-sink checks) |

CI retains one diagnostic retry on Playwright runs, but classifies any test that passes only on retry as flaky and fails the build.

### Heavy integration lanes (CI `main` / `full-ci`)

Integration suites select tests strictly by pytest marker rather than file lists, and fail if a report is empty or contains skipped cases (`.github/scripts/require_executed_tests.py`; enforced by `test_suite_layout.py`):

| Pytest marker | CI lane | Purpose |
| --- | --- | --- |
| `postgres` | Collection & DB integration (`-m "postgres and not radar_integration"`) | Real TimescaleDB migrations, hypertables, retention and concurrency |
| `collection_stack` | MQTT/HTTP collection integration | End-to-end broker/API ingestion and reconnect behavior |
| `radar_integration` | `radar` job | Production `off-key-radar` image on Swarm with real database, checkpoints, crashes and silence alarms |
| `deployment` | `deployment-smoke` (`rehearsal` & `browser`) | Two disposable Swarms testing backup/restore redeployment and zero-downtime frontend cutovers |

To reproduce `radar_integration` locally on a dedicated Docker engine with Swarm initialized and a disposable TimescaleDB URL in `TEST_SCHEMA_DATABASE_URL`:

```bash
uv sync --project backend --all-packages --all-groups --frozen --python 3.14
export TEST_RADAR_DATABASE_IMAGE="$(python3 .github/scripts/release_image.py postgres)"
export TEST_RADAR_SWARM_IMAGE=off-key-radar-integration:local
export TEST_RADAR_DOCKER=1
docker pull eclipse-mosquitto:2.0
docker build -f backend/Dockerfile --target radar \
  --build-context components=./components \
  -t "$TEST_RADAR_SWARM_IMAGE" \
  --build-arg SERVICE_NAME=off-key-radar \
  --build-arg SERVICE_ROOT=services/radar backend
uv run --frozen --project backend python -m pytest -q --tb=short -m radar_integration
```

### Infrastructure and static sites (`infra/`)

```bash
make check-infra
uv run --project infra python infra/scripts/check_static.py
uv run --no-project --with-requirements requirements-docs.txt python sites/docs/build.py --out /tmp/pages-docs
```

## Runtime health probes and logs

=== "From the host"

    ```bash
    curl --fail http://localhost:8000/health
    curl --fail http://localhost:8000/ready/schema
    curl --fail http://localhost:8000/ready
    ```

=== "Inside containers"

    ```bash
    # Backend images omit curl and wget; use Python's stdlib like the container healthchecks do.
    probe='import sys, urllib.request as u; print(u.urlopen(sys.argv[1]).read().decode())'
    docker compose exec core /app/bin/python -c "$probe" http://localhost:8000/health
    docker compose exec core /app/bin/python -c "$probe" http://localhost:8000/ready
    docker compose exec mqtt-radar /app/bin/python -c "$probe" http://localhost:8030/health
    ```

Tail service logs:

```bash
docker compose logs -f core mqtt-radar
docker compose logs --tail 200 core
```

## Triage by symptom

### Web app loads without data

1. Verify `API_PROXY_TARGET` (`http://core:8000` inside Compose; `http://localhost:8000` when running Vite on the host). Compiled Nginx images always proxy `/api` to `API_UPSTREAM`.
2. Check `curl --fail http://localhost:8000/health` and `curl --fail http://localhost:8000/ready`.
3. Inspect `docker compose logs core` for database connection or migration errors.

### Monitor start fails or stays pending

1. Check `/ready` on `core` (<http://localhost:8000/ready>) and inspect active monitors (`GET /v1/monitors` with a bearer token) for exclusive live reading claims.
2. Verify that every custom component in the graph is `tested` (for shadow) or `reviewed` for `live` (`GET /v1/components`), and that `FORECAST_API_URL` is configured if the graph uses `timestral-forecaster@0.1.0` or `window-scorer@0.1.0`.
3. Confirm `mqtt-radar` is healthy and running the runtime named by `TACTIC_RADAR_IMAGE` (`docker compose logs core mqtt-radar`).

### Telemetry is not arriving

1. Confirm the upstream broker, HTTP endpoint or push client is publishing.
2. Check **Sources** for recording policy (`Every message` or `At intervals`, not `Off`) and connection diagnostics, or query `GET /v1/recording/health`.
3. Inspect `docker compose logs core` for credential, allowlist, JSON Pointer or database write errors.

### Evidence or alarms are missing

1. Confirm new rows are advancing in `telemetry` for every reading bound to the monitor.
2. Check the monitor's phase on **Monitoring** (sliding windows and forecasters emit no scores until their warm-up/context minimum is met, or while `waiting_for_model`).
3. Verify whether the monitor is running in **Shadow** mode (which records muted evidence open-dots on charts without creating `anomalies` rows in **Reporting**).
4. Inspect `docker compose logs mqtt-radar` for component traps, fuel exhaustion or checkpoint errors.

## Default local ports (`docker-compose.yml` + override)

| Service | Host port |
| --- | --- |
| Frontend (`react_client`) | `5173` |
| Core API, control & collector (`aberration_core`) | `8000` |
| TimescaleDB (`timescaledb`) | `5432` |
| Mailpit Web UI / SMTP (`mailpit`) | `8025` / `1025` |
| Local MQTT fixture (`source_broker`) | `127.0.0.1:1884` |

*(Note: `make local-up` uses separate loopback ports starting at `5174` and `8002`; see [Local deployment](local-deployment.md).)*

## Related pages

- [Getting started](../getting-started.md)
- [Developer setup](setup.md)
- [Contributing and CI](contributing-ci.md)
- [Environment variables](../reference/environment-variables.md)
- [Backend API](../reference/backend-api.md)
