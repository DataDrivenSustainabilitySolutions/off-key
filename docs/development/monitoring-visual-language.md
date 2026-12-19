# Monitoring visual language

The grammar of nodes, ports, connections and states that every pipeline graph follows.

This page treats the graph as the application's real-time process model. Its
visual language must make a process understandable before it is activated and
explain the same process while it runs. A collection of draggable settings forms
would not meet that standard.

Execution, presentation, reusable designs, immutable revisions, bound runs and
observation envelopes have separate owners. Keep those boundaries.

Unknown component contracts retain their topology for explanation, display
unavailable data types and prevent new connections. The editor must never invent
feature semantics for an unavailable component.

## The grammar

| Concept | Meaning | Visual treatment |
| --- | --- | --- |
| Step family | What a step does: input, normalize, reduce, route, transform, detector, decision policy or evidence output | Family name at the top of the card, with a surface and outline tinted by role; feature processing is teal, detectors violet, policies amber and evidence slate |
| Operation | The catalog implementation and contract selected for that node | Operation name remains visible when a user supplies a custom title |
| Settings summary | What the operation does with its inputs | One muted line naming the settings that differ from their catalog defaults, or chips naming the readings a selection keeps |
| Feature count | How many feature columns a component emits, as the compiler reports them | The number inside the output dot; hover text lists the names |
| Data kind | What crosses a boundary | Matching dot and wire colors: features teal, scores violet, P-values blue and decisions amber; all links share a solid line and arrow style |
| Connection | A directed dependency between operations | Left-to-right ports, orthogonal segments and an arrow; placement never changes execution |
| Ordered feature merge | Column concatenation for one aligned observation | Inspector ordering and accessible incoming ranks |
| Configuration issue | A problem with the current design | Issue badge linked by selection to inspector details |
| Sampled execution state | What the latest detached runtime report says about a component | A separate labeled state badge, with snapshot age and progress in diagnostics |
| Title and arrangement | Presentation of a stable node | Stored outside executable semantics; one geometry definition serves cards and automatic arrangement |

The wire vocabulary distinguishes **features**, **scores**, **P-values** and
**decisions**. Features are ordered, named numeric columns. An anomaly score is
detector-specific; it is not interchangeable with a calibrated P-value. A decision
is the policy result. Evidence is persisted by the terminal output in V1, rather
than exposed as a further routable port. Feature provenance shown for a model
describes its contributing inputs, not the shape of its score output.

Hover text, accessible names and the inspector expose type names without adding
labels to cards. During mouse dragging or two-tap connection, a ring marks valid
targets and incompatible inputs fade. An occupied single input is a valid target:
dropping on it replaces its connection, and its hover text names the connection
it replaces. These hints use the same authoring guard as the inspector, including
cycle and resource limits. Dots have a 28px interaction area around their 16px
visible circle; a features output dot widens to hold its feature count, which
recedes while an edit is checked again. A dot and a count are both drawn around
the middle of their port, on the edge of the card at the height of the wire.
Every connection uses the same
solid line, width and arrow style; data kinds change only its color. A wire
leaves the middle of its output dot and is drawn up to the rim of the input dot
(`PORT_RADIUS` in `routing.ts`), so its arrowhead points at the dot instead of
lying under it; the route itself still ends at the port. Runtime state
uses its own labeled badge, so an invalid draft, an initializing model and a
failed execution do not become the same red node. Wires do not animate imaginary
messages. A sampled badge cannot establish current liveness; snapshot age,
coverage and persistence freshness remain explicit in the existing diagnostics.
Component selection and **Locate selected component** provide a readable detail
view of a larger graph; **Fit entire graph** restores its overview. Keyboard and
narrow-screen navigation use the same component identities and inspector.
Node titles are 16px at the default working scale. Descriptions live in component
settings. The percentage control returns an overview or manually zoomed canvas
to readable size. A new service opens at its Input step and a saved design with
its panels closed; centring a selected step never pans past the graph's start.
Closing settings restores canvas width without discarding edits or moving nodes.

`routing.ts` adapts the pinned MIT React Flow Smart Edge library to the shared
card geometry. It checks returned paths against every box and preserves port
entry/exit directions. Clear aligned connections stay straight; other routes
use 90-degree bends with 5px corner rounding and 8px box clearance. The canvas
memoizes geometry independently of selection and runtime diagnostics. Routing
allocations are bounded for sparse saved coordinates. Bends remain derived
presentation data and are never saved in the executable definition or layout.
Measured node dimensions remain renderer state across data projections so
React Flow retains port bounds during connection hints and live refreshes.
If overlapping boxes physically block a port, dashed end stubs and a short
spacing hint keep the connection identifiable; moving the boxes apart restores
its complete route. The draft remains available for inspection and editing.

Keep the main canvas readable as a continuous process: a component explains its
operation, a port explains its contract, and a link shows the dependency. Do not
repeat the same data label along every wire or add a legend to explain decorative
symbols. A wire carries no permanent label. Pointing at, focusing or selecting it
thickens it and shows a **+** that inserts a step; the **+** sits on a stretch the
wire does not share with other wires, so it always belongs to the wire it is on.
Selection exposes parameters, ordered inputs, feature lineage and live values in
the inspector. More expressive operations should add meaningful typed
capabilities through the catalog, rather than require more permanent annotations
on every connection. A saved layout is for arrangement; it never substitutes for
explicit execution semantics.

## Boundaries that keep this extensible

The persisted Pydantic definition remains the sole execution language. React Flow
is a renderer and interaction surface; `graphPresentation.ts` projects the
definition into it without changing the definition. Component types and parameter
descriptors come from the shared catalog. `semantics.ts` owns the presentation
vocabulary. The canvas, inspector and toolbox share their authoring rules instead
of developing competing interpretations.

V1 intentionally executes one aligned input observation, a feature DAG, one
detector, one policy and one evidence output. Its singleton and input-arity rules
are an explicit current execution profile, enforced by the compiler and mirrored
by the editor's advisory guard. They are not a promise that the execution engine
already supports every graph the renderer could draw.

A new operation that fits this profile should enter through the existing typed
catalog, parameter descriptors, compiler, numerical adapter and tests. A new
execution shape requires a reviewed versioned contract and corresponding runtime
support. In particular, multiple named ports would need stable port identities
and a migration from V1's endpoint pairs; array indices and visual positions must
never acquire that meaning.

Future extensions must define their data semantics, observation/time alignment,
state ownership, readiness, learning/scoring order and recovery behavior before
becoming connectable. Several float-valued model outputs do not become comparable
merely because a wire can connect them. Calibration and provenance need explicit
meaning. Feature concatenation must keep its existing same-observation semantics.
These are admission criteria for a future change, not a plan to implement one now.

The numerical boundary stays equally focused: Aberrant's graph remains a
standalone feature DAG with one terminal model. OFF-KEY owns bindings, strategy
lifecycle, policy, persistence and the visual language. A future application
execution shape must not silently weaken that numerical API or add application
infrastructure to Aberrant.

## Inspiration and verification

[Node-RED's node guide](https://nodered.org/docs/user-guide/editor/workspace/nodes)
separates port labels, configuration errors and runtime status. The
[Node-RED wire guide](https://nodered.org/docs/user-guide/editor/workspace/wires)
also treats links as direct connections between ports. The
[Blender node guide](https://docs.blender.org/manual/en/latest/interface/controls/nodes/parts.html)
locates data contracts at sockets, while
[n8n's connection guide](https://docs.n8n.io/build/understand-workflows/workflow-components/connect-nodes-together)
describes the output-to-input link as data routing. These support keeping the
continuous path visually quiet and exposing detail at its components. The
[KNIME workflow guide](https://docs.knime.com/ap/5.8/analytics_platform_user_guide/)
uses typed ports and distinguishes configured/executed state. These support the
separation used here; their message and batch execution models are not adopted.
[React Flow's handle guide](https://reactflow.dev/learn/customization/handles)
supports explicit handle identity. The V1 adapter uses stable input/output handles
while preserving the existing persisted graph contract.

Regression checks cover incompatible connections, cycles, sparse merge order,
stable edge identity, unknown contracts, retained operation identity and the
score/P-value distinction. Real production browser journeys cover both strategies,
keyboard authoring, custom titles, directional ports, actual backend validation,
reload, dark mode and narrow screens. Existing maximum-graph, live monitoring,
replacement, persistence and software rollback gates remain required.

## Typed ports in the graph composer (preview)

The Dojo's **Graphs** view is a preview of the component format: a graph in the
`aberration.graph/1` format, made of components from a library, each with named,
typed ports. It does not run live monitors; the pipeline editor above still does.

- A node lists its input ports on the left and its output ports on the right, by
  name. A dot's colour is its port type: values and features teal, scores violet,
  p-values blue, events amber and alarms slate, as in the pipeline editor.
- A wire may only join ports whose types fit: the same type, or a value into a
  features port. While a wire is drawn, ports that can take it are ringed and the
  rest fade; their hover text says why not.
- Unlike the pipeline editor, a wire here carries a quiet label with its shape,
  such as "3 features" or "1 value", because a component written for one feature
  runs once per feature and its outputs widen with it.
- A component an agent wrote carries an **Agent** mark on its node, in the library
  and on its card. Opening a node shows its card (title, description, role, method,
  version, author, build and source) and a settings form built from its settings schema.

`features/composer/graph.ts` owns these rules; the host checks them again when it
runs the graph.

**Replay.** A recording (`aberration.recording/1`) opens above the canvas as a
scrubber: a tick slider with a mark at every tick where something fired, steps
of one tick or to the previous or next event, and play. Each port then shows
its value at the current tick under its name; a port that fired, the wire it
leaves on and its node are drawn in the event colour. The selected step lists
every port's full value and an event's reason under **At this tick**. A
recording names the digest of the graph it was made for; after an edit, the
scrubber says the values belong to another version of the graph.

**Replay in the browser.** When the graph has no problems, **Replay in the
browser** runs it here on the readings of the open recording, through the same
WebAssembly components the host runs, and opens the result in the scrubber. It
runs in a worker and stops after 30 seconds, since the browser cannot meter a
component the way the host does. It takes no snapshots, so its recording says
`every` 0. A step that fails ends the replay at that tick, and the scrubber says
where and why; a step that cannot start with its settings stops the replay
before the first tick.
