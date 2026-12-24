# Composer

The graph composer (the **Graphs** view of **Designs** at `/designs`) builds, replays and launches `aberration.graph/1` detection pipelines from typed WebAssembly and host-backed components.

## Reading a component graph

Data flows left to right across one directed acyclic graph, one aligned tick at a time:

1. **Graph inputs** on the left expose either a single reading (`value`, width 1) or an ordered group of readings (`features`, width *N*).
2. **Component nodes** in the middle transform features, forecast or score observations, calibrate scores and evaluate alarm rules. Each node pins an exact `name@version` and `sha256:` content digest so later edits to a component never silently mutate an existing graph or monitor.
3. **Unwired output ports** on the right determine what a running monitor records: unwired `event` or `alarm` ports trigger monitor alarms when they fire, and unwired `score` ports supply the monitor's continuous anomaly score.

### Port types and wiring rules

Every input port accepts exactly one incoming wire, loops are rejected, and port colors indicate the data type crossing each wire:

| Port type | Color | Payload |
| --- | --- | --- |
| `value`, `features` | Teal | Single numeric stream (`value`) or multi-reading numeric vector (`features`). A `value` output may connect into a `features` input; all other wires require exact type matches. |
| `score` | Violet | Continuous anomaly score emitted by a model. |
| `p-value` | Blue | Calibrated probability in `[0, 1]`. |
| `event` | Amber | Triggered condition carrying a plain-language `reason` and numeric `strength`. |
| `alarm` | Slate | Post-processed alarm decision with an evidence time span. |

Wires carry a quiet width label (such as `1 value` or `3 features`) because components declare how they consume multi-reading wires:

- **`per-feature` shape:** connecting an *N*-feature wire automatically instantiates *N* independent copies of the component—one per reading lane—and widens its per-feature outputs to *N* lanes. A width-1 wire connected to another port on the same node broadcasts across all *N* lanes.
- **`joint` shape:** a joint `features` port receives all *N* readings together as a single vector on each tick so multivariate models can evaluate cross-sensor relationships.

Components written by an agent display an **Agent** badge on their card and in the library sidebar.

## Building and saving graphs

| Task | How |
| --- | --- |
| **Start from a template** | Open the templates menu to load **Timestral forecast monitor** (pretrained forecasting + z-score rule on residuals) or **Multivariate correlation monitor** (joint sliding-window scoring across multiple readings) when the model inference service is available. |
| **Add a component** | Pick a component from the library sidebar (**Transforms**, **Models**, **Calibrators**, **Rules**, **Post-processing**) to place it on the canvas. |
| **Wire ports** | Drag from an output port to a compatible input port. Valid target ports highlight with a ring while incompatible ports fade with an explanation on hover. |
| **Configure settings** | Select a node to inspect its card metadata (role, version, author, stage, Rust source) and edit its typed settings in the side panel. |
| **Save to workspace** | Use **Save graph** (requires **Manage monitors**) to store the graph and canvas layout in the shared **Saved graphs** library, or **Ask in chat** to open a conversation referencing the saved graph. |
| **Import / export file** | **Save file** downloads a portable `<name>.graph.json` document; **Open file** loads one back onto the canvas. |

## Replaying on recorded data

Before starting a monitor, replay the graph to inspect every port's output tick by tick:

- **Replay in the browser:** pure-WebAssembly graphs execute directly inside a browser Web Worker using the exact same compiled `.wasm` modules that run on the server (capped at 30 seconds). You can replay against the bundled example recording or open any `.jsonl` / `.json` recording file.
- **Replay on server:** when a graph includes a host-backed remote model (`timestral-forecaster@0.1.0` or `window-scorer@0.1.0`), the button switches automatically to **Replay on server** (`POST /v1/components/replay-graph`), evaluating the graph against open recording data, recent recorded catalogue telemetry, or a [Dojo dataset](dojo.md).

When a replay finishes, the **Replay scrubber** opens above the canvas:

- Step one tick at a time, jump between **Previous event** and **Next event**, or play at 20 ticks/s across the timeline markers showing every tick that fired.
- Live values appear directly beneath each port on the canvas, and nodes/wires highlight in the event color on ticks where they fire.
- Selecting a node lists its full vector outputs and firing reasons under **At this tick**.
- For multivariate models that emit attributions (such as `window-scorer@0.1.0`), both the scrubber and the selected node panel render **Sensor contributions** bars showing each reading's percentage share and raw score at the current tick.

If you edit the graph after running a replay, the scrubber flags that the open recording belongs to an earlier graph digest until you replay again.

## Starting a monitor

Open **Start monitor** from the composer toolbar (or from an agent's graph card in [Chat](agents.md#chat-with-an-agent)):

1. Give the monitor a display name and bind each graph input to one or more recorded numeric readings from the catalogue.
2. Check component readiness:
   - **Run in shadow mode** (checked by default) allows built-in, `tested` and `reviewed` components, and shares readings without raising live alerts.
   - Clearing **Run in shadow mode** starts a **live** monitor, which requires exclusive reading claims and requires every custom component in the graph to hold an approved `live` review (you can request or approve pending reviews directly from the component's card).
3. If the graph uses a pretrained Timestral checkpoint whose weights are not yet cached on the `forecast` service, click **Download** to prefetch them—or start immediately and let the monitor wait in `waiting_for_model` until the download finishes.
4. Optionally adjust the maximum input staleness window (`max_stale_ms`) and click **Start monitor**.
