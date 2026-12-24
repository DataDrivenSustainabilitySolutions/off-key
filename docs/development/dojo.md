# Dojo as a testbed

The Dojo is Aberration's offline testbed where people and agents build components, inject faults, replay detection graphs on frozen data and evaluate ideas before anything runs on live traffic.

Read this page before extending offline datasets, replay tooling or evaluation workflows, and keep it aligned when changing any of the four boundary contracts below.

## Why the Dojo matters

A live monitor can only be observed forward in real time; the Dojo lets an engineer or agent ask questions of historical recordings, write new detection primitives, replay candidate graphs in seconds and compare outcomes without touching live monitors or raising alerts. Detection research, tuning a monitor for a noisy asset and verifying runtime changes all rely on this loop.

## Free inside, fixed at the edges

An unconstrained scratchpad gives an agent complete freedom to run arbitrary scripts and custom metrics—at the cost of producing artifacts that cannot run in production or be reviewed in the web app. Conversely, restricting offline experiments to pre-baked settings prevents anything genuinely new from being tried.

The Dojo grants maximum freedom *inside* an experiment—including writing new stateful Rust algorithms or scripting custom parameter sweeps via the SDK—while fixing four hard contracts at the platform boundary:

| Boundary contract | What the platform fixes | Why it is fixed |
| --- | --- | --- |
| **1. Data in** | Datasets are frozen, immutable snapshots of recorded readings or CSV uploads, paired with non-overlapping anomaly labels and reproducible synthetic faults. | Replays against a dataset ID are repeatable regardless of live telemetry retention or catalogue edits. |
| **2. Components & graphs** | Every step implements `aberration:component@0.1.0` (`components/wit/component.wit`) or the host-inference bridge, pinned by `sha256:` in an `aberration.graph/1` DAG: deterministic, import-free, fuel-bounded, memory-capped and snapshotable. | Any component or graph that succeeds in the Dojo runs identically in a live RADAR monitor without translation or rewrites. |
| **3. Results & review** | Replays emit one structured output shape: tick-level port recordings (`aberration.recording/1`), firing timestamps and reasons, multivariate sensor attributions, Wasm fuel profiles and label metrics (precision, recall, detection delay). | Members can inspect any agent's work visually in Composer or Chat in minutes without reading ad-hoc scripts or log files. |
| **4. Evaluation integrity** | Holdout ground-truth isolation (`labels_hidden`), content-addressed digests (`sha256`) and append-only promotion and monitor rationale records. | Claims that a new component or graph improves detection survive overfitting and test-set leakage. |

### The component promotion ladder

Agent-authored code climbs an explicit promotion ladder from experiment to production:

1. **`draft`:** Rust source (`src/lib.rs`) compiled inside an offline Linux user/network/mount namespace sandbox (`unshare` + `chroot`). Runnable in single-component and graph replays only; visible only to members and the authoring agent key.
2. **`tested`:** reached automatically when a replay on recorded telemetry passes every tick within fuel and memory bounds without NaN outputs or traps. Eligible immediately for **shadow** monitors (which score live data without alerting).
3. **`reviewed`:** approved for `shadow` or `live` under the installation's promotion policy (`ask` with four-eyes member review, `reviewer` model inspection, or scoped `automatic` rules). Required before any custom component can run in a **live** monitor.

Once promoted, a custom component is indistinguishable from a built-in step: it shares the same typed ports, settings schema, Wasmtime fuel caps and keyframed checkpoint recovery.

### Holdout separation

Because agents optimizing a graph will naturally fit whatever feedback they can observe, evaluation integrity is enforced by access control rather than prompt instructions. Marking a dataset with **Hide labels from agents** (`labels_hidden: true`) withholds ground-truth labels, pending-label proposals, fault metadata, labelled CSV exports and `label_evaluation` scores from every agent key while preserving full evaluation metrics for members.

## What works today

- **Sandboxed component authoring and promotion:** `POST /v1/components`, `/build`, `/replays`, `/reviews` and `/v1/component-policy` (exposed to agents via `get_component_template`, `write_component`, `replay_component` and `request_component_review`). Incremental rebuilds complete in under a second.
- **Multi-node graph replay (browser, server and CLI):**
  - **In-browser Web Worker** (`Replay in the browser` in Composer) runs pure-Wasm `aberration.graph/1` pipelines via `jco`-transpiled modules with bit-identical IEEE-754 parity against Wasmtime.
  - **Server replay** (`POST /v1/components/replay-graph` and `replay_graph` MCP tool / SDK helper) executes `aberration-host` inside an isolated namespace, batches host-backed `timestral-forecaster@0.1.0` and `window-scorer@0.1.0` calls, computes multivariate `peak_attributions` and per-firing `attributions`, and evaluates precision, recall and detection delay against dataset labels.
  - **Local CLI without a stack:** `./components/component record pinned.json readings.csv` (and `--keyframes` mid-stream resumption) replays graphs directly from the command line with flat streaming memory.
- **Frozen datasets and round-trip CSVs:** snapshot copies of recorded telemetry (`POST /v1/dojo/datasets/history`) and wide/long CSV imports (`POST /v1/dojo/datasets/csv`), plus streaming wide CSV export (`GET /v1/dojo/datasets/{id}/csv`) with optional `0`/`1` label columns.
- **Series and dataset profiling:** `GET /v1/dojo/datasets/{id}/profile` and `/series/{series_id}/profile` summarize cadence, noise, level shifts, cross-series correlations and ACF/PACF seasonality up to 1,000,000 points.
- **Labelling workflows:** interactive chart brush intervals, live-alarm episode suggestions (`/label-suggestions`), and agent or rule-based pending label proposals (`/pending-labels` and `/pending-labels/by-rule`).
- **Synthetic fault injection:** `POST /v1/dojo/datasets/{id}/faults` (and `replay_graph(faults=[...])`) plants reproducible `step`, `drift`, `gain`, `noise`, `spike`, `freeze`, `gap` and `out_of_range` anomalies scaled to short-term series noise, recording each fault automatically as a ground-truth label on a new dataset copy.
- **Holdout protection:** `hide_labels` / `labels_hidden` blocks label reads, label-scored metrics and overlap-oracle writes from agent keys across all Dojo and replay endpoints.

## What comes next

Planned extensions—each required to preserve the four boundary contracts above:

1. **Pre-committed evaluation protocols and multi-arm experiment tables:** first-class multi-graph × multi-dataset sweep protocols over `aberration.graph/1` with frozen pre-run evaluation criteria, append-only attempt ledgers and Pareto trade-off views in the web app.
2. **Confirmed incident feedback loop:** turning operator-confirmed or dismissed live alarms in **Reporting** directly into ground-truth labels and explicit false-alarm budgets that evaluation protocols can target.
3. **Browser-side custom component previews:** loading newly compiled server `library_components` builds dynamically into the browser Web Worker without round-tripping pure-Wasm replays to the server.
