# Developer setup

Set up the local contributor toolchain, choose a run mode and run the pre-push quality checks.

## Prerequisites

| Tool | Version / role |
| --- | --- |
| Python | 3.12 or 3.14 (CI tests both; production images run 3.14) |
| [uv](https://docs.astral.sh/uv/) | Python workspace dependency and command runner |
| Node.js & npm | Node.js 24 (frontend app, browser Wasm transpilation and TypeScript SDK checks) |
| Rust & `wasm-tools` | Pinned in `rust-toolchain.toml` with `wasm32-unknown-unknown` + `wasm-tools 1.264.0` (needed when editing `components/`) |
| Docker with Compose | Local stack, database and browser E2E container |

## Install dependencies

From the repository root:

```bash
uv sync --project backend --all-packages --all-groups --frozen
npm --prefix frontend ci
```

Omit `--frozen` on `uv sync` only when intentionally updating `backend/uv.lock`.

If you modify Rust components or `aberration-host` under `components/`, install the pinned WebAssembly tooling as well:

```bash
rustup toolchain install
./dev/install-wasm-tools.sh
npm --prefix components/browser ci
```

## Run modes

### Isolated branch preview (`make local-up`)

Use [Local deployment](local-deployment.md) (`make local-init && make local-up`) to build and run the current checkout as a self-contained stack with compiled frontend assets, independent ports (`127.0.0.1:5174`), its own database volume and optional multi-broker MQTT/HTTP fixtures.

### Full stack in Compose (`docker compose up`)

```bash
cp .env.example .env
docker compose up -d --build
```

Loads `docker-compose.override.yml` automatically for published local ports (`5173`, `8000`, `5432`, `8025`) and live file sync.

### Host Vite + containerized backend

For rapid frontend iteration against containerized `core`, `mqtt-radar` and `timescaledb`:

1. Start the backend services with `docker compose up -d timescaledb database-roles core mqtt-radar mailpit`.
2. Export `API_PROXY_TARGET=http://localhost:8000` on the host.
3. Run `npm --prefix frontend run dev`.

| Setting | Host process | Inside Compose |
| --- | --- | --- |
| Vite `/api` proxy (`API_PROXY_TARGET`) | `http://localhost:8000` | `http://core:8000` |
| PostgreSQL host (`POSTGRES_HOST`) | `localhost` (mapped port) | `timescaledb` |
| Service logs | Terminal stdout | `docker compose logs -f <service>` |

## Local quality gate

Run `make check` before every push. It inspects the files changed since `origin/main` and runs the matching fast CI suites in order:

```bash
make check                 # fast checks for paths touched on this branch
make check ARGS=--all      # every fast suite (backend, components, frontend, static)
make check ARGS=--browser  # also run route-mocked Playwright journeys in Docker
```

Install the Git pre-commit hook once per clone:

```bash
uv run --project backend pre-commit install
```

For targeted iteration while editing one area:

```bash
uv run --project backend ruff check .
uv run --project backend ty check --project backend
uv run --project backend python -m pytest backend/tests/path/to/test_file.py -q
python3 dev/check.py --components
npm --prefix frontend test
```

## Troubleshooting

| Symptom | Likely cause | Action |
| --- | --- | --- |
| Host Vite fails `/api` requests | `API_PROXY_TARGET` still points to `http://core:8000` | Set `API_PROXY_TARGET=http://localhost:8000` in the shell running Vite. |
| `core` restarts on boot | Schema migration or `database-roles` job failed | Inspect `docker compose logs database-roles core timescaledb`. |
| Monitors stay `pending` | `core` is not ready or no `mqtt-radar` replica matches `TACTIC_RADAR_IMAGE` | Check <http://localhost:8000/ready> and `docker compose logs core mqtt-radar`. |
| Generated type or fixture check fails | OpenAPI models or Rust components changed without regenerating artifacts | Run `uv run --project backend python backend/scripts/generate_pipeline_types.py` or `python3 components/fixtures/composer.py`. |

## Related pages

- [Getting started](../getting-started.md)
- [Local deployment](local-deployment.md)
- [Architecture](architecture.md)
- [Testing and debugging](testing-debugging.md)
- [Contributing and CI](contributing-ci.md)
