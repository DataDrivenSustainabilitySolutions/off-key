# Forecast and model inference service

Serves pretrained forecasting and multivariate scoring models to host-backed pipeline steps, so model weights stay out of every worker.

The model inference service (`off-key-forecast`) serves two host-backed node types
in `aberration.graph/1` pipelines:

- **`timestral-forecaster@0.1.0`** (`POST /v1/forecast`): univariate per-feature
  quantile forecasting via Mistral's Timestral checkpoints and a zero-weight
  `seasonal-naive` baseline.
- **`window-scorer@0.1.0`** (`POST /v1/infer`, `task: "score_window"`): joint
  multivariate sliding-window `[context, features]` anomaly scoring. Ships with
  two zero-weight pure-NumPy CPU baselines (`multivariate/pca-reconstruction` and
  `multivariate/mahalanobis-distance`) and uses the same capability-advertised
  (`task`, `device: "cpu" | "cuda"`, `multivariate`, `max_batch`) contract for
  future GPU transformer scorers.

RADAR workers and server-side graph replays send windows over the parent
process's stdio host-call bridge, so WebAssembly sandboxes remain
network-isolated (`unshare --net`) and no model weights live in any worker image.

## How it is deployed

Production runs one `forecast` task on a backend node, from its own image. The
image carries CPU-only PyTorch and the `timestral` package (the service's
`timestral` extra, locked in `backend/uv.lock`); its build fails when they are not
installed or cannot compute. No other image carries them.

- The service has no published port and no route. It joins the app network only,
  where workers reach it as `http://forecast:8020`.
- Every call but `/health/live` needs a bearer token. The service, core (`api` /
  `control`), and every RADAR worker read it from the Swarm secret
  `FORECAST_API_TOKEN`; it is never in a container's environment. Monitors are
  children of the RADAR pool and read the pool's secret.
- The browser never reaches the service. The composer calls
  `GET /v1/components/host-models`, `POST /v1/components/host-models/download`,
  and `POST /v1/components/replay-graph` on the API, which proxies model status,
  weight downloads, and batched server replays to the model inference service.
- The RADAR pool is deployed with the address as `FORECAST_API_URL`; monitors
  inherit it from the pool. Core also reads `FORECAST_API_URL` (with fallback to
  `TACTIC_FORECAST_API_URL`) to expose host-backed models and run server replays.
- Optional GPU split: set `GPU_INFERENCE_API_URL` (and optionally
  `GPU_INFERENCE_API_TOKEN`) alongside `FORECAST_API_URL` to attach a second
  CUDA-backed inference worker. `InferenceRouter` merges `/v1/models` from both
  workers and routes each request by `model` ID to the worker that serves it.
- Concurrency inside each worker is bounded by `FORECAST_MAX_CONCURRENT_INFERENCES`
  (default `2`) so concurrent replays and live monitors cannot oversubscribe CPU
  or GPU memory.
- A release waits for the task's health check and then asks `/health/live` from
  the app network (the readiness check `forecast endpoint`). It never waits for
  weights.

The token is derived from `jwt_secret` unless the environment vault sets
`forecast_api_token` (at least 32 characters). The derivation is a one-way hash,
so a worker that holds the token learns nothing about the internal credential.

## Weights

Weights are not in the image. The service downloads a checkpoint from the Hugging
Face Hub into the `forecast_models` volume (`/models`) when it is asked for it:
by **Download** in the `timestral-forecaster@0.1.0` card or Start monitor panel,
or automatically when starting a monitor or replaying a graph that uses it. The
backend node therefore needs outbound HTTPS to `huggingface.co` and the hosts it
redirects downloads to. While weights download, a live monitor stays running and
reports `waiting_for_model` until scoring resumes; the smallest checkpoint is
ready within seconds. **Download** needs the `manage_monitors` permission. The
service downloads one checkpoint at a time; the others wait their turn.

The volume is node-local and outlives redeployments, so a checkpoint downloads
once. A task rescheduled to another backend node downloads what it is asked for
again.

Each checkpoint is pinned to the Hub commit it was tested at
(`forecast_timestral_checkpoints` in the `stack_prepare` role defaults, rendered
into `FORECAST_TIMESTRAL_MODELS` as `repo@commit`). `/v1/models` and every
forecast report that commit as the model's revision. To move a checkpoint to a
newer commit, change its pin and release; the new weights download on first use
and the old ones stay in the volume until it is cleaned.

The service offers all four checkpoints, because the composer offers them and a
graph that names a checkpoint the service does not offer is rejected before
starting. A checkpoint that nobody uses is never downloaded or loaded.

## Sizing

Measured on a 4-core x86-64 machine with `FORECAST_TORCH_THREADS=2`, one series,
512 values of context, one step ahead (what a monitor asks with every value; a
`stride > 1` amortizes calls across `stride` ticks):

| Checkpoint | Download on a fast link | On disk | Forecast, median / 95th percentile |
| --- | --- | --- | --- |
| `mistralai/Timestral-5M` | 3 s | 21 MB | 17 ms / 30 ms |
| `mistralai/Timestral-28M` | 7 s | 111 MB | 59 ms / 67 ms |
| `mistralai/Timestral-123M` | 11 s | 490 MB | 134 ms / 164 ms |
| `mistralai/Timestral-209M` | 13 s | 837 MB | 212 ms / 231 ms |

Resident memory is about 85 MB before any model is loaded and grows as
checkpoints are used: 0.3 GB with the smallest loaded, 0.4 GB with the two
smallest, 0.9 GB with three and 1.7 GB with all four. Loading the largest
checkpoint peaks at 2.5 GB for a moment. A loaded checkpoint stays loaded until
the task restarts. A full batch of long series (16 series of 4,096 values, 96
steps ahead) did not raise that peak.

The defaults follow from this: a 4 GB memory limit and 2 CPUs
(`forecast_memory_limit`, `forecast_cpu_limit`), with 512 MB and a quarter CPU
reserved (`forecast_memory_reservation`, `forecast_cpu_reservation`). All
forecasts share those CPUs: a monitor that gets one value per second and uses the
largest checkpoint keeps the service busy about a fifth of the time, so many
monitors on the larger checkpoints need more CPUs, a larger `stride`, or the
smaller checkpoints.

## Settings

| Ansible variable | Default | Becomes |
| --- | --- | --- |
| `forecast_api_url` | `http://forecast:8020` | `TACTIC_FORECAST_API_URL` for core, `FORECAST_API_URL` for the RADAR pool |
| `forecast_api_token` (vault, optional) | derived from `jwt_secret` | Swarm secret `FORECAST_API_TOKEN` |
| `forecast_timestral_checkpoints` | the four checkpoints, each with its commit | `FORECAST_TIMESTRAL_MODELS` |
| `forecast_torch_threads` | `2` | `FORECAST_TORCH_THREADS` |
| `forecast_memory_limit`, `forecast_cpu_limit` | `4G`, `2` | the task's limits |
| `forecast_memory_reservation`, `forecast_cpu_reservation` | `512M`, `0.25` | the task's reservations |

[Environment variables](../reference/environment-variables.md#forecast-service)
lists what the service and the workers read.

## When something is wrong

| What you see | What it means |
| --- | --- |
| Monitor start or replay rejects a Timestral graph with `FORECAST_API_URL is not configured` | Core has no `FORECAST_API_URL` / `TACTIC_FORECAST_API_URL` configured. |
| A live monitor skips scoring while reporting `waiting_for_model` | The service did not answer, or the checkpoint is still downloading. Scores resume automatically once ready. |
| Start monitor refuses a checkpoint as not offered | The graph names a checkpoint that `FORECAST_TIMESTRAL_MODELS` does not offer. |
| The card or Start monitor panel says the forecast service does not answer | Core could not reach the service within 3 seconds, or the service refused its token. Check the `forecast` task's state and logs. |
| A checkpoint is listed as **Download failed**, or `/v1/models` shows it as `failed` | Its download failed; the reason is listed with it (usually no route to the Hub). **Retry download**, or the next start/replay, asks again. |
| The release fails on `forecast endpoint` | The task is not running or not reachable on the app network; read its task errors and logs. |

The `timestral-forecaster@0.1.0` card and Start monitor panel show what the
service holds. To query the service directly from the `core` container:

```bash
docker exec "$(docker ps -q -f name=off-key_core | head -1)" /app/bin/python -c \
  "from off_key_core.utils.forecast_client import service_client; [print(m.id, m.status, m.revision) for m in service_client().models()]"
```

## Local development

The local stacks leave the service out, because its image is large. Start it with
the `forecast` Compose profile and give the workers its address:

```bash
make local-up LOCAL_ARGS=--forecast
```

With plain Compose, set `FORECAST_API_URL=http://forecast:8020` in `.env` and run
`docker compose --profile forecast up -d --build`. A development machine uses no
token.

## Licence

The Timestral code is Apache 2.0. The weights are under Mistral AI's Modified MIT
licence; they are downloaded from Mistral's repositories at run time and are not
redistributed with this project.
