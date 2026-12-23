# Components

A component is one step of a pipeline: a small typed stream function written
in Rust and compiled to a WebAssembly component. The contract is
[`wit/component.wit`](wit/component.wit). The same `.wasm` file runs on the
server under Wasmtime and in the browser, and gives the same outputs to the bit.

The host runs one component on a CSV (`replay`, for writing a component) or a
graph of components on recorded readings (`record`, the Dojo engine), and
records every port at every tick.

## Layout

- `wit/component.wit`: ports, settings, the card, and `init`, `step`, `learn`, `snapshot`, `restore`.
- `guest/`: the `Component` trait and `component!` macro every Rust component uses.
- `builtin/rolling-mean`, `builtin/zscore-rule`: the first built-in components.
- `builtin/moving-mad`, `builtin/half-space-trees`: ports of aberrant's `MovingMAD` and
  `HalfSpaceTrees`. The trees draw from a port of numpy's `default_rng` (SeedSequence and PCG64),
  so a seed builds the same trees as in aberrant.
- `agent/cusum-drift`, `agent/mad-score`: two components fresh agents wrote in step 1's trial, kept as
  the library's first agent-written entries.
- `template/`: what `./component new` copies.
- `host/`: `aberration-host`, which describes a component, replays a CSV through it, and runs
  graphs under Wasmtime, with a fuel budget per tick, a 16 MiB memory cap per instance (all its
  memories together) and NaN
  canonicalisation, and no imports at all.
- `browser/`: runs the same component in Chromium and Node through jco and checks every output against Wasmtime.
- `fixtures/`: recorded-looking readings and outputs from an independent Python version of each built-in.

## Update the released components

The core and RADAR images copy the built-ins in `components/release/`. The
composer gets its library, graph pins and browser bindings from the same
builds. The two example agents' components only ship in the browser. Drafts
in `dist/` still need approval to run as monitors.

Run these commands from the repository root with Node.js 24 and rustup.

```sh
rustup toolchain install
cargo install wasm-tools --locked --version 1.264.0
npm --prefix components/browser ci
python3 components/fixtures/composer.py
python3 components/fixtures/composer.py --check
```

Commit the generated files together with the Rust changes. The check rebuilds
the files in a temporary directory and compares every byte. Saved graphs keep
their original digests. To use a changed built-in, add it from the updated
library and replay the new graph before starting a monitor.

## Write a component

You need Rust with the `wasm32-unknown-unknown` target and `wasm-tools`
(`cargo install wasm-tools --locked --version 1.264.0`).

Run these from `components/`; the script resolves file arguments from there.

```sh
./component new ewma-smoother               # drafts/ewma-smoother from the template
$EDITOR drafts/ewma-smoother/src/lib.rs
./component build drafts/ewma-smoother      # dist/ewma-smoother.wasm, about a second
./component describe ewma-smoother          # the card as JSON
./component replay ewma-smoother fixtures/readings.csv --settings '{"alpha": 0.1}'
./component replay ewma-smoother fixtures/readings.csv --settings '{"alpha": 0.1}' --expect expected.jsonl
```

The component is a type that implements `Component`; the type is its state.
`use aberration_guest::prelude::*;` brings in everything below.

- `card()` names the ports, settings and role. Inputs and outputs are matched by position.
  - Roles: `Transform` (value or features in, features out), `Model` (features in, a score out),
    `Calibrator` (score in, p-value out), `Rule` (features, score or p-value in, an event out),
    `PostProcessing` (event in, alarm out).
  - Port types: `Value`, `Features`, `Score`, `PValue`, `Event`, `Alarm`; shapes `PerFeature`
    (the component sees one number) or `Joint` (the whole vector).
  - Setting kinds: `Integer(IntegerRange { min, max, default })`, `Number(NumberRange { .. })`,
    `Boolean(default)`, `Choice(Choices { options, default })`.
- `init(&Settings)` builds the state. Settings arrive checked against the card, with defaults filled in;
  read them with `settings.integer("size")` (an `i64`), `.number` (`f64`), `.boolean` and `.choice` (`&str`).
- `step(&mut self, &Tick)` handles one observation. `input_number(tick, i)?` gives input `i` as
  `Option<f64>`, `None` when it has no value this tick, and fails if the input is not a number.
  A joint features input arrives as a vector: `input_vector(tick, i)?` gives `Option<&[f64]>`.
  `tick.time` is milliseconds as an `i64`. Return one `Option<PortValue>` per output port;
  `None` means nothing this tick. Scores and features are `PortValue::Number`, events
  `PortValue::Event(Event { reason, strength })`.
- `learn` is only called when the card says `learns: true`.
- `#[derive(Serialize, Deserialize)]` on the type is the snapshot: everything in it is saved.
- Replace the template's description and test with your own. Unit tests run natively with
  `cargo test --manifest-path drafts/NAME/Cargo.toml`.

Rules the host enforces:

- No imports: no clock, files, network or randomness. The tick's time is the only time there is.
- A reading that is not a finite number arrives as a missing value, and so does a vector with
  such a number in it; every number a component
  gives must be finite, or the step fails.
- A snapshot names the component version and settings it was taken with and only restores into those.
- Every tick has a fuel budget (10 million instructions by default; `--fuel` changes it), setting up
  and snapshotting get 100 million, and the instance a 16 MiB memory cap over all its memories.
- A `Failure` fails the step with its plain-words message and the host drops the instance; a panic stops the component.

## Replay format

The readings CSV has `time` (milliseconds) and one column per input port, named as on the card.
An empty cell is no value. A replay writes one JSON line per tick:

```json
{"outputs":{"fired":{"reason":"x = 45.6763 is 30.30 standard deviations above the mean of the last 30 values","strength":30.302172878571753}},"time":1766000900000}
```

`--expect` compares with such lines (numbers within `--tolerance`, 1e-9 relative by default; event
reasons are not compared). `--format bits` writes numbers as their 64-bit patterns, which is what the
browser check compares. `--restart-at N` snapshots after N ticks and goes on from a restored instance.

## Graphs

A pipeline is a graph of component versions (`aberration.graph/1`):

```json
{
  "format": "aberration.graph/1",
  "title": "Spikes in the smoothed oven temperatures",
  "inputs": [
    {"id": "temp", "readings": [
      {"source": "oven-1", "entity": "sensor", "field": "temperature"},
      {"source": "oven-1", "entity": "sensor", "field": "door-temperature"}
    ]}
  ],
  "nodes": [
    {"id": "smooth", "component": "rolling-mean@0.1.0", "digest": "sha256:…", "settings": {"size": 10}},
    {"id": "spike", "component": "zscore-rule@0.1.0", "digest": "sha256:…", "settings": {"size": 30}}
  ],
  "wires": [
    {"from": "temp", "to": "smooth.x"},
    {"from": "smooth.mean", "to": "spike.x"}
  ]
}
```

```sh
./component pin graph.json > pinned.json      # fill in each node's digest from dist/
./component record pinned.json readings.csv    # the recording, one JSON line per tick
```

- `component` is `name@version`: the library file `name.wasm`, whose card has that version.
  A name is lowercase letters, digits and dashes.
  `digest` is `sha256:` and the hex sha256 of that file, so a later build never changes a graph.
- Ids of inputs and nodes are unique, made of letters, digits, `_` and `-`. A graph input names one `reading`
  (a `value` wire of width 1) or several `readings` (a `features` wire of width n).
- A wire goes from a graph input `id` or an output `node.port` to an input `node.port`. Every
  input port gets exactly one wire. The graph has no loops; nodes run in dependency order,
  and otherwise in the order of `nodes`.
- A wire fits when both ports have the same type, or a `value` goes into `features`.
- A per-feature input on a wire of n features runs the node as n instances, instance i seeing
  feature i; a wire of width 1 broadcasts to all. Two widths above 1 on one node are refused.
  Per-feature outputs have the node's width.
- A joint `features` input sees the wire as one vector, and only when every feature has a value.
  A joint input of another type takes a wire of width 1. A joint output has width 1 and is
  refused on a node that runs as several instances; a joint `features` output is a vector whose
  length is only known when it runs, so it may only feed joint ports.
- The host checks every value a component gives against its port: the right kind, every number
  finite, a p-value in 0 to 1. Anything else stops the replay.

The readings CSV has `time` (milliseconds, increasing) and a column per reading: the input's `id`,
or `id[0]`, `id[1]`, … for several readings. An empty or non-finite cell is no value.

The recording (`aberration.recording/1`) is a header line and one line per tick:

```json
{"every":250,"format":"aberration.recording/1","from":1766000000000,"graph":"sha256:…","host":"0.1.0","ticks":2000,"to":1766001999000}
{"ports":{"smooth.mean":[42.18378,20.11],"spike.fired":[{"reason":"x = 42.18378 is 15.76 standard deviations above the mean of the last 30 values","strength":15.76},null],"temp":[45.6763,20.1142]},"time":1766000900000}
```

- `ports` has every graph input and every `node.port` output. A port of width 1 carries a value
  or `null`; a port of width n > 1 is always a list of n values or `null`s; a joint `features`
  output is a list or `null`.
- `graph` is the sha256 of the graph file's canonical JSON (RFC 8785: keys sorted, no whitespace,
  numbers as JavaScript writes them), so `JSON.stringify` with sorted keys gives the same digest.
- When a component fails, runs out of fuel or memory, or gives a value its port does not carry,
  the recording ends with `{"failure":{"node","instance","tick","time","reason"}}` and the host
  exits with an error that names the node, tick and reason. `instance` is the feature it ran on.
  Problems found before the first tick (a graph that does not fit, a missing component, settings a
  component refuses) write no recording: the host exits with every problem listed.
- `--expect recording.jsonl` compares instead of writing, ignoring the header's `graph`
  (it changes with every build of the components) and reasons the expected file leaves out.

### Keyframes

Port values are recomputed, not stored. What a replay needs to start mid-stream is a snapshot of
every instance, like a keyframe in a video:

```sh
./component record pinned.json readings.csv --keyframes keyframes.jsonl > recording.jsonl
./component record pinned.json readings.csv --keyframes keyframes.jsonl --from 1234 --to 1500
```

- Every replay snapshots every instance before every 250th tick (`--every N` changes it) and goes on
  from an instance restored from that snapshot. So a replay from a keyframe continues from exactly
  the state the full one did, down to its fuel use, and a snapshot that does not restore fails at
  once. The interval is in the recording's header as `every`, since it is part of what the
  recording depends on.
- `--keyframes FILE` writes those snapshots when recording from the first tick. The file appears
  only when the replay ends; a replay that stops keeps the keyframes before the stop.
- `--from T --keyframes FILE` restores the nearest keyframe at or before tick T, replays silently up
  to T and records ticks T to `--to` (the last tick by default). The header's `from`, `to` and
  `ticks` describe that window. Without `--keyframes`, `--from` replays from the first tick. If a
  node fails before T, the failure line follows the header.
- `./component check` proves that replays started at a keyframe, between two and at the last tick
  give the same lines, to the bit, as the full replay, also under a fuel budget that stops it.

The keyframes file (`aberration.keyframes/1`) is a header and one line per keyframe:

```json
{"every":250,"format":"aberration.keyframes/1","graph":"sha256:…","host":"0.1.0"}
{"nodes":{"smooth":["AQxyb2xsaW5n…","…"],"spike":["…","…"]},"readings":"sha256:…","tick":250,"time":1766000250000}
```

`nodes` holds each node's snapshots, one per instance, in base64. `readings` is a sha256 over every
reading the graph read before the keyframe's tick (each time, then each value's bits or a gap). A
keyframe is used only with the graph and host in the header and the same readings before it; the
host refuses any other.

## Checks

`make check` runs these when `components/` changes:

```sh
cargo fmt --all --check && cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace                 # unit tests, natively
./component check                      # build the built-ins, replay fixtures/checks.tsv,
                                       # record fixtures/graph-checks.tsv
```

The browser check needs a Chromium that Playwright can launch, so it runs by hand. It builds a built-in first, transpiles it with jco, and compares Chromium and Node with Wasmtime:

```sh
cd browser && npm ci && node compare.mjs zscore-rule ../fixtures/readings.csv '{"size": 30}'
```

`python3 fixtures/aberrant_reference.py`, with aberrant installed, rewrites what aberrant itself
gives for the ported built-ins. The ports match it exactly (`--tolerance 0`) on every tick.

`python3 fixtures/composer.py` rewrites the graph composer's fixtures in `frontend/src/features/composer/fixtures/`:
the library (every component's card, digest, author and source), an example graph and its replay recording.
It also transpiles every component with jco into `frontend/src/features/composer/builds/`, with a `manifest.json` of their digests,
so the composer can replay a graph in the browser. Run `npm ci` in `browser/` first.

`python3 fixtures/reference.py` rewrites the readings and the expected outputs from an
independent Python version of each built-in.

## How long the agent loop takes

Measured on 4 cores with the template's dependencies already built: a new draft
builds in about 3 seconds, a change to it in 0.3 to 0.7 seconds, and a replay of
2,000 ticks takes 0.1 seconds. Six fresh agents (three on a large model, three on
a small one) each wrote one of an EWMA smoother, a CUSUM drift rule and a median
absolute deviation score from a written spec. All six matched an independent
Python reference on every tick, five on their first replay; no WebAssembly build failed.
