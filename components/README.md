# Components

A component is one step of a pipeline: a small typed stream function written
in Rust and compiled to a WebAssembly component. The contract is
[`wit/component.wit`](wit/component.wit).

This is the first part of step 1 of the component format work: the contract
and the first two built-in components. The host that replays them under
Wasmtime and in the browser comes next.

## Layout

- `wit/component.wit`: ports, settings, the card, and `init`, `step`, `learn`, `snapshot`, `restore`.
- `guest/`: the `Component` trait and `component!` macro every Rust component uses.
- `builtin/rolling-mean`, `builtin/zscore-rule`: the first built-in components.
- `template/`: the starting point for a new component.

## The contract in short

A component imports nothing, so it has no clock, files, network or randomness
beyond what a tick hands in. It exports:

- `describe() -> card`: title, description, role, category, version, the input and
  output ports with their types and shapes, the settings with their kinds and ranges,
  and whether it learns.
- `init(settings) -> instance`: settings are checked against the card, with defaults filled in.
- `instance.step(tick) -> outputs`: one observation in, one optional value per output port out.
- `instance.learn(tick, verdict)`: only called when the card says the component learns.
- `instance.snapshot()` and `restore(settings, snapshot)`: the whole state as bytes, so a
  replay can start mid-stream. A snapshot names the component version and settings it was
  taken with and only restores into those.

A reading that is not a finite number reaches a component as a missing value, and every
number a component gives must be finite, or the step fails. After a failed step the host
drops the instance.

## Write a component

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
- `init(&Settings)` builds the state. Read settings with `settings.integer("size")` (an `i64`),
  `.number` (`f64`), `.boolean` and `.choice` (`&str`).
- `step(&mut self, &Tick)` handles one observation. `input_number(tick, i)?` gives input `i` as
  `Option<f64>`, `None` when it has no value this tick, and fails if the input is not a number.
  `tick.time` is milliseconds as an `i64`. Return one `Option<PortValue>` per output port;
  `None` means nothing this tick. Scores and features are `PortValue::Number`, events
  `PortValue::Event(Event { reason, strength })`.
- `#[derive(Serialize, Deserialize)]` on the type is the snapshot: everything in it is saved.

## Build and test

You need Rust with the `wasm32-unknown-unknown` target and `wasm-tools`
(`cargo install wasm-tools --locked`).

```sh
cargo test --workspace
cargo build --release --target wasm32-unknown-unknown -p zscore-rule
wasm-tools component new target/wasm32-unknown-unknown/release/zscore_rule.wasm -o zscore-rule.wasm
```
