# Monitoring pipelines

How `aberration.graph/1` component graphs are authored, compiled in a sealed sandbox, replayed identically in the browser and on the server, promoted through review gates and executed as live RADAR monitors.

For the visual canvas rules and port color grammar, see [Monitoring visual language](monitoring-visual-language.md).

## The `aberration.graph/1` execution contract

Every pipeline—whether built visually in `GraphComposer` (`frontend/src/features/composer/`), authored by an agent over MCP, or running inside `mqtt-radar`—is a self-contained JSON document in `aberration.graph/1` format (`components/host/src/graph.rs`):

```json
{
  "format": "aberration.graph/1",
  "title": "Cooling circuit strainer watch",
  "inputs": [
    {
      "id": "circuit",
      "readings": [
        { "source": "plant", "entity": "cooling-1", "field": "flow" },
        { "source": "plant", "entity": "cooling-1", "field": "pressure" },
        { "source": "plant", "entity": "cooling-1", "field": "pump-speed" }
      ]
    }
  ],
  "nodes": [
    {
      "id": "scorer",
      "component": "window-scorer@0.1.0",
      "digest": "sha256:…",
      "settings": { "model": "multivariate/pca-reconstruction", "context": 64, "stride": 1 }
    },
    {
      "id": "rule",
      "component": "zscore-rule@0.1.0",
      "digest": "sha256:…",
      "settings": { "size": 60, "threshold": 3.0, "direction": "above" }
    }
  ],
  "wires": [
    { "from": "circuit", "to": "scorer.x" },
    { "from": "scorer.score", "to": "rule.x" }
  ]
}
```

Key invariants enforced identically by `frontend/src/features/composer/graph.ts`, `off_key_domain` and `aberration-host`:

- **Content-addressed pinning:** each node names `component` (`<name>@<version>`) and `digest` (`sha256:<hex>` of the compiled `.wasm` binary, or of the RFC 8785 canonical card JSON for host-backed remote components). Rebuilding or publishing a newer component version never alters existing graphs or running monitors.
- **Canonical graph digest:** a graph's own identity is the `sha256:` of its RFC 8785 (JSON Canonicalization Scheme) serialization, keeping canvas node coordinates (`layout`) completely separate from executable identity.
- **Strict DAG wiring:** input and node IDs are unique (`[A-Za-z0-9_-]+`), every node input port receives **exactly one** wire, cycles are rejected, and execution follows Kahn's topological sort (breaking ties by `nodes` declaration order).
- **Port type & shape compatibility:**
  - Six port types: `value`, `features`, `score`, `p-value` (checked in `[0, 1]`), `event` (`{reason, strength}`) and `alarm` (`{event, evidence_from, evidence_to}`). Wires require `from == to`, except `value → features` which widens cleanly.
  - A graph input declaring a single `reading` has `PortType::Value` and width `Lanes(1)`; declaring `readings` of length *n* produces `PortType::Features` of width `Lanes(n)`.
  - Connecting `Lanes(n)` (`n > 1`) into a `per-feature` input runs the node as *n* independent component instances in parallel lanes (while width-1 inputs on the same node broadcast across all *n* lanes; two distinct widths `> 1` on one node are rejected).
  - Connecting into a `joint` `features` input delivers the full *n*-element vector to a single instance. A `joint` `features` output has dynamic vector width (`Width::Vector`) and may feed only downstream `joint` ports.

Saved workspace graphs live in `/v1/components/graphs` (storing `{name, description, graph, layout}`).

## Component contract and Wasmtime host

All WebAssembly components target `components/wit/component.wit` (`package aberration:component@0.1.0`). The world exports `describe`, `init`, `restore` and an `instance` resource (`step`, `learn`, `snapshot`), and **imports nothing**—no WASI, no clock, no filesystem, no sockets and no ambient entropy.

Rust components depend only on `aberration_guest` (`components/guest/`) and implement the `Component` trait via `component!`:

- `card()` declares metadata, `Role` (`Transform`, `Model`, `Calibrator`, `Rule`, `PostProcessing`), typed ports and bounded `Settings` (`Integer`, `Number`, `Boolean`, `Choice`). `cards.py` validates that declared output port types match the component's role.
- `step(&mut self, &Tick)` processes one observation timestamp (`tick.time` in epoch ms). Non-finite inputs arrive as `None`; returning any non-finite `f64` or out-of-bounds `p-value` immediately fails the tick.
- Deriving `Serialize` and `Deserialize` on the component struct provides deterministic binary state snapshots (`snapshot` / `restore`) bound to the component version and settings.

`aberration-host` (`components/host/`, built on Wasmtime) enforces deterministic execution budgets on every instance:

| Resource | Limit |
| --- | --- |
| Per-tick instruction fuel | `10,000,000` instructions default (`1,000 ..= 1,000,000,000`) |
| Init / describe / snapshot / restore fuel | `100,000,000` instructions |
| Linear memory across instance memories | `16 MiB` (`MEMORY_LIMIT`) |
| Floating-point determinism | Cranelift NaN canonicalization enabled; relaxed SIMD, multi-memory and memory64 disabled |

For browser replays (`Replay in the browser`), `components/fixtures/composer.py` transpiles built-in and fixture `.wasm` files with `jco` into `frontend/src/features/composer/builds/`, and `components/browser/compare.mjs` verifies bit-exact IEEE-754 output parity between Chromium, Node.js and Wasmtime.

## Host-backed remote model steps

Two built-in component types delegate heavy numerical or neural inference to `off-key-forecast` (`components/host/src/builtin_remote.rs` and `off_key_core/components/host_builtins.py`):

- **`timestral-forecaster@0.1.0`** (`runtime: "remote-forecast"`): buffers causal `context` windows per lane, requests `horizon`-step quantile forecasts every `stride` ticks (`POST /v1/forecast`), outputs normalized anomaly `score`, `residual` and `expected`, and emits sideband calibrated forecast intervals plus up to 64 look-ahead trajectory points.
- **`window-scorer@0.1.0`** (`runtime: "remote-inference"`): buffers `[context, features]` multivariate windows, calls `POST /v1/infer` (`task: "score_window"`) every `stride` ticks for `multivariate/pca-reconstruction` or `multivariate/mahalanobis-distance`, outputs the joint `score`, and emits sideband `AttributionRecord` per-feature contribution scores.

`aberration-host` itself never opens network sockets. Instead, it writes newline-delimited JSON-RPC requests on stdout and reads responses on stdin from its parent Python supervisor (`sandbox.py` during offline replay, `component_runner.py` in RADAR):

- **Offline replay (`record --host-calls`)** dry-schedules due inference windows and batches up to `MAX_FORECAST_BATCH = 64` windows per HTTP call (capped at `256` RPC calls per sandbox replay).
- **Live streaming (`stream`)** dispatches due ticks synchronously (capped at `16` host calls per tick) with `retryable_unavailable=True`: if weights are still downloading or `forecast` returns a transient error, RADAR marks the monitor `waiting_for_model` and skips scoring cleanly without crashing the workload.
- **CPU / GPU routing:** `InferenceRouter` in `core` merges `/v1/models` from `FORECAST_API_URL` and optional `GPU_INFERENCE_API_URL`, routing each request to the worker advertising that `model` ID.

## Sealed compilation and replay sandbox

Custom Rust components submitted via `POST /v1/components` (`write_component`) are compiled and single-component replayed inside `off_key_domain/services/components/sandbox.py`:

1. **Source guard (`source_check.py`):** caps `src/lib.rs` at 200,000 characters and rejects `include!`, `include_str!`, `include_bytes!`, `macro_rules!`, external `mod name;`, crate-level `#![...]` attributes and non-allowlisted proc macros before invoking `rustc`.
2. **Namespace & chroot isolation:** builds and replays execute inside `unshare --user --map-root-user --net --mount --pid --fork --kill-child` and `chroot` onto a 64 MiB `tmpfs` containing read-only bind mounts of `/usr`, the pinned Rust toolchain, the offline Cargo crate cache (`CARGO_NET_OFFLINE=true`), `COMPONENTS_DIR` (`components/`) and a persistent build cache (`COMPONENT_BUILD_DIR`) so incremental edits compile in under a second.
3. **Hard ceilings:** `COMPONENT_BUILD_SECONDS` (90 s), `COMPONENT_BUILD_MEMORY_MB` (3,072 MiB address space), 4 MiB maximum `.wasm` output, `COMPONENT_REPLAY_SECONDS` (30 s) and `COMPONENT_REPLAY_TICKS` (200,000 ticks).

## Promotion ladder and policy rules

Each `library_components` row is immutable (`id = "sha256:" + sha256({name, source})`, linked to `parent_id`). Versions advance monotonically:

1. **`draft`:** initial state on creation (`unbuilt` → `built` or `failed`). Visible to all members and only to the authoring agent key.
2. **`tested`:** promoted automatically (`decided_by = "replay"`) the first time `POST /v1/components/{id}/replays` completes every tick without error. Eligible immediately for **shadow** monitors.
3. **`reviewed`:** requested via `POST /v1/components/{id}/reviews` for `target: "shadow" | "live"`. Evaluated against `component_policy_rules`, scored by specificity (`+2` matching `agent_id`, `+1` matching card `role`; default `"ask"`):
   - `"automatic"`: approved immediately.
   - `"reviewer"`: inspected by `AnthropicComponentReviewer` (`ASSISTANT_MODEL` when `ANTHROPIC_API_KEY` is set and source/diff fit size bounds), falling back to `"ask"` if unavailable or inconclusive.
   - `"ask"`: enters `waiting` until a member with `manage_monitors` approves or declines (`POST /v1/components/{id}/reviews/{promotion_id}`). Four-eyes separation prevents a member from deciding their own review request.

Built-in files in `COMPONENT_LIBRARY_DIR` (`components/release/`) and host built-ins bypass `library_components` stage checks by exact SHA-256 digest verification.

## Live execution in RADAR

Starting a monitor (`POST /v1/monitors/component-graph`) verifies component digests and stage eligibility, records the four-field `rationale` and author attribution in append-only `monitor_records`, claims readings (exclusively for live monitors; shared for shadow monitors) and writes a `radar_workloads` row.

Inside the leased `off_key_radar` child process:

1. **Telemetry log reading & alignment:** `TelemetryLogReader` reads `telemetry` rows by `log_seq`, reorders out-of-order event timestamps within a bounded buffer, and `MessageProcessor` + `SensorStateCache` align readings using learned arrival cadences and staleness windows (plus optional graph-level `max_stale_ms`).
2. **Persistent host stream:** `ComponentGraphDetectionService` materializes verified `.wasm` artifacts into a private directory and runs `aberration-host stream <graph.json> --library <dir> --fuel <fuel>`.
3. **Output extraction & attributions:** only **unwired** output ports produce monitor decisions—unwired `event` / `alarm` ports fire anomalies (or muted evidence `alarm = false, muted = true` when `shadow = true`), while `anomaly_score` takes the maximum `|event.strength|` when firing or maximum unwired `.score` port otherwise. Sideband `window-scorer` feature scores normalize into `detector_results[].attributions` (`[{target: reading_id, score, share}]`), and `timestral-forecaster` outputs populate `forecasts` (with `issued` forward trajectories).
4. **Silence tracking:** `SilenceAlarms` (`silence.py`) monitors inter-arrival gaps on live monitors, raising one `silence` anomaly when a reading exceeds its configured `max_silence_seconds` or 1.5× its longest gap over the past 24 hours.
5. **Keyframed checkpoints:** on phase transitions, periodic intervals and graceful shutdown, RADAR sends `{"command": "snapshot"}` to `aberration-host stream`, bundles the node keyframes with `log_seq` and per-reading watermarks, signs the payload with `RADAR_CHECKPOINT_SECRET` (HMAC-SHA256), and upserts `radar_runtime_checkpoints` fenced by the prior signature.

## Agent and MCP integration

Gateway routes opt in to agent keys via `openapi_extra=OPEN_TO_AGENTS` (`x-agent-access: "any"`) or `STARTS_SERVICES` (`x-agent-access: "start"`, requiring `agent.starts` in `{"shadow", "live"}`). `backend/tests/contracts/test_access_matrix.py` enforces exact parity between route decorators and `GATEWAY_AGENT_ACCESS`.

`api/mcp_server.py` and `api/mcp_tools.py` expose 30 stateless `@tool` wrappers at `POST /v1/mcp` that call the gateway's own routes in-process using the caller's bearer key—inheriting all route validation, holdout-dataset label filtering (`labels_hidden`), rate limits and error messages without a separate authorization layer.
