# Monitoring visual language

The visual grammar of nodes, typed ports, wires, replay states and inline graph previews shared by the Composer, Chat and Monitor views.

A component graph is the application's executable process model rather than a collection of settings cards: its visual grammar must make data types, feature widths and stage readiness legible before launch, and explain tick-by-tick behavior during replay and live monitoring.

## Node and port grammar

Every node in an `aberration.graph/1` canvas (`frontend/src/features/composer/`) displays a consistent visual structure:

| Element | Meaning | Visual treatment |
| --- | --- | --- |
| **Role & authorship** | Component role (`transform`, `model`, `calibrator`, `rule`, `post-processing`) and origin | Role header on the card; agent-written components carry an orange **Agent** badge (`#9a3412` light / `#fdba74` dark) in the library and on the canvas. |
| **Title & version** | Pinned component `name@version` (or graph input slot) | Clear primary heading at working zoom; selecting the node reveals full card metadata, digest, promotion stage and Rust source in the side panel. |
| **Named ports** | Positional typed inputs (left edge) and outputs (right edge) | Labeled port rows with color-coded connection dots matching the port's data type. |
| **Port data type** | Payload crossing a boundary (`value`, `features`, `score`, `p-value`, `event`, `alarm`) | Semantic color shared by the port dot and outgoing wire: `value` and `features` **teal**, `score` **violet**, `p-value` **blue**, `event` **amber**, `alarm` **slate**. |
| **Wire width & broadcasting** | Number of parallel lanes carried by a wire | Subtle label on the wire (such as `1 value` or `3 features`), making `per-feature` lane broadcasting (`1 → N` or `N → N`) vs `joint` vector reduction explicit at a glance. |
| **Promotion & model readiness** | Whether a custom component or remote checkpoint can start in shadow or live | Distinct stage badges (`Draft`, `Tested`, `Waiting review`, `Reviewed (shadow)`, `Reviewed (live)`) and host-model weight status (`Ready`, `Downloading`, `Not downloaded`), never conflated with wiring errors. |

## Wiring and layout rules

`frontend/src/features/composer/graph.ts` owns client-side type and width inference, mirroring `components/host/src/graph.rs` on the server:

- **Interactive connection feedback:** while dragging a wire from an output port, compatible target input ports highlight with a focus ring while incompatible inputs fade and explain the mismatch on hover (type incompatibility, mismatched multi-lane widths above 1, or graph cycle).
- **Single-wire inputs:** every component input port accepts at most one wire, and cycles are prevented before a wire can commit.
- **Strict separation of layout and execution:** node `(x, y)` coordinates live in a separate `layout` object alongside the `aberration.graph/1` document. Moving or arranging nodes never changes the graph's RFC 8785 canonical `sha256:` digest or invalidates a component snapshot.
- **Quiet wires:** wires use uniform stroke weight and arrowheads, encoding data kind solely through color and concise lane-width labels without animated decorative particles.

## Replay scrubber and tick inspection

Opening or running an `aberration.recording/1` replay mounts `ReplayScrubber` directly above the canvas, turning the static graph into a deterministic time-travel debugger:

- **Timeline navigation:** a full-range tick slider marks every tick where an `event` or `alarm` port fired, paired with single-tick step controls, **Previous event** / **Next event** jumps and 20 ticks/s playback.
- **In-place port readouts:** each port displays its concrete numeric value or firing state at the current tick directly beneath its port name on the node card. Nodes and outgoing wires that fired on the active tick highlight in the event color.
- **Detail & attribution inspection:** selecting a node populates **At this tick** in `NodePanel` with full vector values, event reasons and—when the node or graph emits multivariate attributions—normalized horizontal **Sensor contributions** bars (`%` share and raw score per reading).
- **Provenance guard:** every recording header pins the canonical `sha256:` digest of the graph that produced it. If the user edits nodes, wires or settings afterward, the scrubber immediately notes that the displayed recording belongs to an earlier version of the graph until a fresh replay runs.

## Inline previews in Chat (`GraphCard` and `GraphInspectModal`)

When an agent proposes or updates a pipeline in [Chat](../user-guide/agents.md#chat-with-an-agent), `GraphCard` (`features/conversations/GraphCard.tsx`) renders a compact, non-interactive SVG DAG projection (`GraphPreviewSvg`) using the exact same left-to-right topological ordering and port color tokens, paired with component approval badges and replay metrics.

Clicking **Inspect** or **Start monitor** opens `GraphInspectModal` over the conversation: the full interactive canvas in read-only topology mode alongside node cards, inline component review approval (`ComponentCuration`) and `StartMonitorPanel`, preserving one visual grammar from first chat sketch to running monitor.
