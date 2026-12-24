# Forecast and model inference service

Internal model-serving sidecar (`off-key-forecast`) executing pretrained forecasting checkpoints and multivariate sliding-window scorers so heavy weights and PyTorch dependencies stay out of `core` and `mqtt-radar`.

The service backs two host-bridged component types in `aberration.graph/1` pipelines:

- **`timestral-forecaster@0.1.0`** (`POST /v1/forecast`): per-feature univariate quantile forecasting via Mistral's Timestral checkpoints (`5M`, `28M`, `123M`, `209M`) plus a zero-weight `seasonal-naive` baseline.
- **`window-scorer@0.1.0`** (`POST /v1/infer`, `task: "score_window"`): joint multivariate `[context, features]` window scoring (`multivariate/pca-reconstruction` and `multivariate/mahalanobis-distance`), advertising hardware capabilities (`task`, `device: "cpu" | "cuda"`, `multivariate`, `max_batch`) on `/v1/models` so CPU and GPU workers share one routing contract.

Both live RADAR monitors and server-side graph replays stay network-isolated inside `aberration-host` (`unshare --net`), forwarding batched or streaming inference calls through their parent Python process over a stdio JSON-RPC bridge.

## Deployment architecture

Production runs one `forecast` task on a backend Swarm node built from `services/forecast/service` (carrying CPU-only PyTorch and `timestral` locked in `backend/uv.lock`):

- **Internal-only network:** publishes no host ports and exposes no Traefik route; `core` and `mqtt-radar` reach it on `app-network` at `http://forecast:8020`.
- **Shared bearer authentication:** every endpoint except `/health/live` requires `FORECAST_API_TOKEN`, mounted as a Swarm secret into `forecast`, `core` and `mqtt-radar` (derived automatically via a one-way hash of `jwt_secret` unless overridden by `forecast_api_token` in the vault).
- **Browser isolation:** browsers never contact `forecast` directly. The Composer calls `GET /v1/components/host-models`, `POST /v1/components/host-models/download` and `POST /v1/components/replay-graph` on `core`.
- **Optional GPU worker split:** setting `GPU_INFERENCE_API_URL` (and optional `GPU_INFERENCE_API_TOKEN`) attaches a secondary CUDA-backed inference worker; `InferenceRouter` merges `/v1/models` across both endpoints and routes each request by `model` ID.
- **Bounded concurrency:** `FORECAST_MAX_CONCURRENT_INFERENCES` (default `2`) caps simultaneous inference executions per worker so concurrent graph replays cannot starve live monitors or oversubscribe RAM/VRAM.
- **Non-blocking release readiness:** production releases verify `/health/live` (`forecast endpoint`) without waiting for checkpoint downloads.

## Checkpoint weights

Container images ship without model weights. Checkpoints download on demand from Hugging Face Hub into the `forecast_models` volume (`/models`)—either when a member with **Manage monitors** clicks **Download** on the component card / **Start monitor** panel, or automatically on first monitor start or server replay:

- The backend node running `forecast` requires outbound HTTPS access to `huggingface.co` and its CDN redirects.
- Downloads run serially inside the service. While a checkpoint downloads, live monitors stay up and report `waiting_for_model`, resuming scoring automatically as soon as weights load.
- Every checkpoint is pinned to a tested Hugging Face commit hash (`forecast_timestral_checkpoints` → `FORECAST_TIMESTRAL_MODELS` as `repo@commit`), reported as `revision` on `/v1/models`. Unused checkpoints are never downloaded or loaded into memory.
- Because `forecast_models` is node-local, rescheduling `forecast` onto a different backend node re-downloads requested checkpoints once on first use.

## Resource sizing

Measured on a 4-core x86-64 host (`FORECAST_TORCH_THREADS=2`, single series, 512-point context, 1-step horizon; configuring `stride > 1` on `timestral-forecaster@0.1.0` amortizes latency across `stride` ticks):

| Checkpoint | Fast-link download | Disk size | Inference latency (median / p95) |
| --- | --- | --- | --- |
| `mistralai/Timestral-5M` | ~3 s | 21 MB | 17 ms / 30 ms |
| `mistralai/Timestral-28M` | ~7 s | 111 MB | 59 ms / 67 ms |
| `mistralai/Timestral-123M` | ~11 s | 490 MB | 134 ms / 164 ms |
| `mistralai/Timestral-209M` | ~13 s | 837 MB | 212 ms / 231 ms |

Idle process RSS starts around `85 MB`, rising to `0.3 GB` with `5M` loaded, `0.4 GB` with `5M + 28M`, `0.9 GB` with three checkpoints and `1.7 GB` with all four loaded simultaneously (peaking briefly around `2.5 GB` while `209M` initializes). Loaded checkpoints remain resident until container restart.

Production defaults allocate a **`4 GB` memory limit and `2` CPUs** (`512 MB` and `0.25` CPU reserved). At 1 tick/s with `stride=1`, a single monitor on `Timestral-209M` consumes roughly 20% of that CPU budget; use smaller checkpoints, increase `stride` (default `16`), or raise CPU limits when running many high-rate forecaster monitors.

## Ansible configuration

| Variable | Default | Rendered target |
| --- | --- | --- |
| `forecast_api_url` | `http://forecast:8020` | `TACTIC_FORECAST_API_URL` (`core`) and `FORECAST_API_URL` (`mqtt-radar`) |
| `forecast_api_token` (vault, optional) | Derived from `jwt_secret` | Swarm secret `FORECAST_API_TOKEN` |
| `forecast_timestral_checkpoints` | Four `repo@commit` pins | `FORECAST_TIMESTRAL_MODELS` |
| `forecast_torch_threads` | `2` | `FORECAST_TORCH_THREADS` |
| `forecast_memory_limit`, `forecast_cpu_limit` | `4G`, `2` | Swarm task limits |
| `forecast_memory_reservation`, `forecast_cpu_reservation` | `512M`, `0.25` | Swarm task reservations |

See [Environment variables](../reference/environment-variables.md#forecast-service) for runtime flags.

## Troubleshooting

| Symptom | Cause & action |
| --- | --- |
| Monitor start or replay rejects graph with `FORECAST_API_URL is not configured` | Enable the `forecast` profile and set `FORECAST_API_URL` (or `TACTIC_FORECAST_API_URL`) on `core` and `mqtt-radar`. |
| Live monitor reports `waiting_for_model` | Checkpoint is still downloading or `forecast` is temporarily unreachable; scoring resumes automatically once ready. |
| Checkpoint refused as not offered | Graph references a checkpoint omitted from `FORECAST_TIMESTRAL_MODELS`. |
| Composer reports forecast service unreachable | `core` could not reach `FORECAST_API_URL` within 3 s or `FORECAST_API_TOKEN` mismatched; inspect `forecast` container status and logs. |
| Checkpoint shows **Download failed** | Outbound HTTPS to `huggingface.co` failed; check network egress and click **Retry download** (or start/replay again). |
| Release fails on `forecast endpoint` | `forecast` task failed health check or cannot bind port `8020` on `app-network`; inspect task logs. |

Inspect live model state directly from `core`:

```bash
docker exec "$(docker ps -q -f name=off-key_core | head -1)" /app/bin/python -c \
  "from off_key_core.utils.forecast_client import service_client; [print(m.id, m.status, m.revision) for m in service_client().models()]"
```

## Local development

Local Compose stacks omit `forecast` by default to keep everyday builds fast. Enable it on demand:

```bash
# Isolated branch preview:
make local-up LOCAL_ARGS=--forecast

# Default Compose stack (set FORECAST_API_URL=http://forecast:8020 in .env):
docker compose --profile forecast up -d --build
```

## License

Timestral runtime code is licensed under Apache 2.0. Pretrained checkpoint weights are published under Mistral AI's Modified MIT License, downloaded at runtime from Hugging Face Hub and never redistributed in Aberration images.
