# Components

A component is one step of a pipeline: a small typed stream function written
in Rust and compiled to a WebAssembly component. The contract is
[`wit/component.wit`](wit/component.wit). The same `.wasm` file runs on the
server under Wasmtime and in the browser, and gives the same outputs to the bit.

This is step 1 of the component format work: the contract, two built-in
components, a host that replays recorded readings, and the browser check.
The host that runs a graph of components comes next.

## Layout

- `wit/component.wit`: ports, settings, the card, and `init`, `step`, `learn`, `snapshot`, `restore`.
- `guest/`: the `Component` trait and `component!` macro every Rust component uses.
- `builtin/rolling-mean`, `builtin/zscore-rule`: the first built-in components.
- `template/`: what `./component new` copies.
- `host/`: `aberration-host`, which describes a component and replays a CSV through it under Wasmtime,
  with a fuel budget per call, a 16 MiB memory cap and NaN canonicalisation, and no imports at all.
- `browser/`: runs the same component in Chromium and Node through jco and checks every output against Wasmtime.
- `fixtures/`: recorded-looking readings and outputs from an independent Python version of each built-in.

## Write a component

You need Rust with the `wasm32-unknown-unknown` target and `wasm-tools`
(`cargo install wasm-tools --locked`).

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
  `tick.time` is milliseconds as an `i64`. Return one `Option<PortValue>` per output port;
  `None` means nothing this tick. Scores and features are `PortValue::Number`, events
  `PortValue::Event(Event { reason, strength })`.
- `learn` is only called when the card says `learns: true`.
- `#[derive(Serialize, Deserialize)]` on the type is the snapshot: everything in it is saved.
- Replace the template's description and test with your own. Unit tests run natively with
  `cargo test --manifest-path drafts/NAME/Cargo.toml`.

Rules the host enforces:

- No imports: no clock, files, network or randomness. The tick's time is the only time there is.
- A reading that is not a finite number arrives as a missing value; every number a component
  gives must be finite, or the step fails.
- A snapshot names the component version and settings it was taken with and only restores into those.
- Every call has a fuel budget (10 million instructions by default) and the instance a 16 MiB memory cap.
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

## Checks

`make check` runs these when `components/` changes:

```sh
cargo fmt --all --check && cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace                 # unit tests, natively
./component check                      # build the built-ins, replay fixtures/checks.tsv
```

The browser check needs a Chromium that Playwright can launch, so it runs by hand. It builds a built-in first, transpiles it with jco, and compares Chromium and Node with Wasmtime:

```sh
cd browser && npm ci && node compare.mjs zscore-rule ../fixtures/readings.csv '{"size": 30}'
```

`python3 fixtures/reference.py` rewrites the readings and the expected outputs from an
independent Python version of each built-in.

## How long the agent loop takes

Measured on 4 cores with the template's dependencies already built: a new draft
builds in about 3 seconds, a change to it in 0.3 to 0.7 seconds, and a replay of
2,000 ticks takes 0.1 seconds. Six fresh agents (three on a large model, three on
a small one) each wrote one of an EWMA smoother, a CUSUM drift rule and a median
absolute deviation score from a written spec. All six matched an independent
Python reference on every tick, five on their first replay; no WebAssembly build failed.
