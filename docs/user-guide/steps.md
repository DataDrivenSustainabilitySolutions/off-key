# Components

Every node in a detection graph is a versioned component with typed input/output ports, validated settings and deterministic state snapshots.

Components fall into two runtime kinds that connect seamlessly in the same `aberration.graph/1` pipeline:

- **WebAssembly components** compiled from Rust against the `aberration:component@0.1.0` WIT contract. They run identically in the browser (for instant interactive replay) and on the server under Wasmtime (`aberration-host`), with zero host imports, NaN canonicalization, a per-tick instruction fuel budget and a 16 MiB memory cap per instance.
- **Host-backed model components** executed by the internal [Forecast and model inference service](../operations/forecast-service.md) over a network-isolated stdio bridge, keeping multi-hundred-megabyte neural weights and linear-algebra runtimes out of worker containers.

## Component roles

The library groups components into five roles based on what they consume and emit:

| Role | Typical inputs | Required outputs | Purpose |
| --- | --- | --- | --- |
| **Transforms** (`transform`) | `value` or `features` | `features` | Clean, smooth, lag, normalize or combine readings into derived features. |
| **Models** (`model`) | `features` (`per-feature` or `joint`) | `score` (plus optional `features`, forecasts or attributions) | Measure how unusual the current tick or sliding window is. |
| **Calibrators** (`calibrator`) | `score` | `p-value` | Convert raw model scores into calibrated probabilities in `[0, 1]`. |
| **Rules** (`rule`) | `features`, `score` or `p-value` | `event` | Decide when an observation crosses a threshold and attach a human-readable `reason` and `strength`. |
| **Post-processing** (`post-processing`) | `event` | `alarm` | Debounce, coalesce or mute raw events before raising an alarm. |

In a running monitor, any **unwired** `event` or `alarm` output port triggers an anomaly when it fires, and any unwired `score` output port supplies the continuous anomaly score plotted on evidence charts.

## Built-in WebAssembly components

Shipped in `components/release/` inside both `core` and `mqtt-radar`, pre-approved for shadow and live monitors:

| Component | Role | Shape | Ports | Key settings & behavior |
| --- | --- | --- | --- | --- |
| **Rolling mean** (`rolling-mean@0.1.0`) | Transform | `per-feature` | `x` (`features`) → `mean` (`features`) | `size` (default `10`). Neumaier-compensated sliding-window mean of the last `size` finite values; emits nothing until the window fills and skips missing ticks without evicting prior values. |
| **Z-score rule** (`zscore-rule@0.1.0`) | Rule | `per-feature` | `x` (`features`) → `fired` (`event`) | `size` (default `30`), `threshold` (default `3.0`), `direction` (`both`, `above` or `below`). Compares incoming `x` causally against the mean and sample standard deviation of the *preceding* `size` values before inserting `x`, emitting an `event` with the exact z-score and summary text when exceeded. |
| **Moving MAD** (`moving-mad@0.1.0`) | Model | `per-feature` | `x` (`features`) → `score` (`score`) | `window_size` (default `256`), `warm_up` (default `0`, meaning full window), `min_mad` (default `1e-12`). Robust modified z-score `\|x - median\| / max(1.4826 × MAD, min_mad)` over the preceding window, resilient to outlier contamination. |
| **Half-space trees** (`half-space-trees@0.1.0`) | Model | `joint` | `x` (`features`, scaled to `[0, 1]`) → `score` (`score` in `[0, 1]`) | `n_trees` (default `10`), `height` (default `8`), `window_size` (default `250`), `seed` (default `0`). Streaming multivariate ensemble of random axis-aligned trees that swaps reference and learning mass profiles every `window_size` complete vectors. |

The browser composer also bundles two example agent-authored components for offline exploration—**CUSUM drift** (`cusum-drift@0.1.0`, two-sided standardized cumulative-sum drift rule) and **MAD score** (`mad-score@0.1.0`, median-absolute-deviation scorer)—complete with inspectable Rust source code.

## Host-backed model components

Available whenever `FORECAST_API_URL` points to the model inference service (`--profile forecast` locally, deployed by default in production):

### Timestral forecaster (`timestral-forecaster@0.1.0`)

Univariate quantile forecasting (`per-feature` input `x` → `score`, `residual` and `expected` outputs, plus calibrated forecast bands and forward trajectories on evidence charts):

| Setting | Options / range | Purpose |
| --- | --- | --- |
| `model` | `mistralai/Timestral-5M` (default), `Timestral-28M`, `Timestral-123M`, `Timestral-209M`, `seasonal-naive` | Pretrained Hugging Face checkpoint (downloaded on demand into `/models`) or zero-weight seasonal-naive baseline. |
| `context` | `16–2048` (default `128`) | Number of recent finite observations fed as context (starts forecasting once at least 16 arrive). |
| `horizon` | `1–128` (default `16`) | Steps forecast ahead per inference call. |
| `stride` | `1–128` (default `16`, capped at `horizon`) | Ticks between inference calls; cached multi-step forecasts score intermediate ticks to amortize CPU/GPU cost. |
| `interval` | `80%`, `90%` (default), `98%` | Quantile interval width used both to normalize the anomaly `score` (`\|y - median\| / half_width`) and to shade the calibrated forecast band on charts. |

Pair `timestral-forecaster@0.1.0` with `zscore-rule@0.1.0` on `residual` (or a threshold rule on `score`) to alert on sustained departures from the expected trajectory.

### Window scorer (`window-scorer@0.1.0`)

Joint multivariate sliding-window scoring (`joint` input `x` → `score` output, plus per-sensor attribution shares):

| Setting | Options / range | Purpose |
| --- | --- | --- |
| `model` | `multivariate/pca-reconstruction` (default), `multivariate/mahalanobis-distance` | `pca-reconstruction` fits SVD retaining 90% variance on the standardized preceding window and scores reconstruction error on the latest tick; `mahalanobis-distance` fits a 5%-shrunk covariance matrix and scores normalized Mahalanobis distance. |
| `context` | `16–2048` (default `64`) | Sliding window length in ticks. |
| `stride` | `1–64` (default `1`) | Ticks between window evaluations. |

Whenever `window-scorer@0.1.0` scores a multi-reading input, it computes per-feature contribution scores alongside the joint anomaly score, surfacing percentage attribution bars in the Composer scrubber, on the monitor's **Evidence** tab, in **Reporting** alarm investigations and over MCP.

## Custom components, promotion stages and reviews

When built-in steps are not enough—for instance, when a physical relation between pump speed, flow and pressure or a three-phase balance gate needs domain-specific arithmetic—an [agent](agents.md) (or a developer using `components/component` or the `/v1/components` API) writes a single-file Rust component (`src/lib.rs`).

Every version is immutable and identified by `sha256(name, source)`. Selecting any non-remote component in the Composer or in Chat reveals its card, settings schema, `.rs` source export and promotion status:

| Stage | How a version reaches it | Where it may run |
| --- | --- | --- |
| **Draft** (`draft`) | Created via `write_component` / `POST /v1/components` and compiled inside an offline Linux user/network/mount namespace sandbox. | Single-component and multi-node offline replays only. Agents see only their own drafts plus all versions past draft. |
| **Tested** (`tested`) | Automatically promoted the first time a replay on recorded telemetry completes every tick without runtime failure, NaN output or fuel exhaustion. | Offline replays and **Shadow** monitors. |
| **Reviewed** (`reviewed`) | Approved via a review request (`POST /v1/components/{id}/reviews`) for `shadow` or `live` target under the installation's promotion policy. | **Shadow** monitors (when reviewed for `shadow` or `live`) and **Live** monitors (when reviewed for `live`). |

### Promotion policy

Review requests (`Request shadow review` / `Request live review` on a component card in Composer or Chat) are governed by rules configured by administrators (`GET` / `PUT /v1/component-policy`), matched from most specific (agent key + component role) to general:

- **`ask` (default):** places the component in **Waiting review** until a member with **Manage monitors** approves or declines it with an optional note. Four-eyes review is enforced: a member cannot approve their own review request.
- **`reviewer`:** runs an automated code and diff review using the server's configured `ASSISTANT_MODEL` when `ANTHROPIC_API_KEY` is set, falling back to human `ask` review if unconfigured or uncertain.
- **`automatic`:** immediately approves matching review requests (typically used only for trusted internal automation keys or low-risk targets).
