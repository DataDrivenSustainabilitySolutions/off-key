//! Runs Aberration components under Wasmtime.
//!
//! ```text
//! aberration-host describe <component.wasm>
//! aberration-host replay <component.wasm> <readings.csv> [--settings JSON]
//!     [--format json|bits] [--restart-at N] [--expect outputs.jsonl] [--tolerance T]
//!     [--fuel N] [--fuel-per-tick]
//! aberration-host pin <graph.json> [--library DIR]
//! aberration-host record <graph.json> <readings.csv> [--library DIR] [--fuel N]
//!     [--format json|bits] [--expect recording.jsonl] [--tolerance T]
//!     [--keyframes FILE --every N | --keyframes FILE --from TICK] [--to TICK]
//! aberration-host stream <graph.json> [--library DIR] [--fuel N]
//!     [--format json|bits] [--restore FILE]
//! ```
//!
//! `replay` runs one component: its CSV has `time` and one column per input
//! port, named as on the card, and it writes one JSON line per tick with each
//! output port's value or null, and with `--fuel-per-tick` the fuel that tick's
//! step burned. `record` runs a graph of components and writes the replay
//! recording, every port at every tick, and can snapshot every node every N
//! ticks or start from the nearest snapshot. `stream` keeps a graph warm and
//! steps one JSON tick per stdin line (for live monitors). `pin` fills in
//! each node's digest from the library. The formats are in
//! `components/README.md`.

mod builtin_remote;
mod engine;
mod graph;
mod record;
mod replay;
mod stream;

use std::path::PathBuf;
use wasmtime::error::{Context, Result, bail};

fn main() {
    if let Err(error) = run() {
        eprintln!("{error:#}");
        std::process::exit(1);
    }
}

fn bits(format: &str) -> Result<bool> {
    match format {
        "bits" => Ok(true),
        "json" => Ok(false),
        other => bail!("--format is json or bits, not {other}"),
    }
}

fn run() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let command = args
        .next()
        .context("say what to do: describe, builtins, replay, pin, record or stream")?;
    match command.as_str() {
        "builtins" => {
            println!(
                "{}",
                serde_json::to_string_pretty(&builtin_remote::builtins_json())?
            );
            Ok(())
        }
        "describe" => {
            let component: PathBuf = args
                .next()
                .context("give the component's .wasm file")?
                .into();
            let host = engine::Host::load(&engine::engine()?, &component)?;
            println!(
                "{}",
                serde_json::to_string_pretty(&replay::card_json(host.card()))?
            );
            Ok(())
        }
        "replay" => {
            let component: PathBuf = args
                .next()
                .context("give the component's .wasm file")?
                .into();
            let readings: PathBuf = args.next().context("give the readings CSV")?.into();
            let mut options = replay::Options::default();
            while let Some(flag) = args.next() {
                let mut value = || args.next().with_context(|| format!("{flag} needs a value"));
                match flag.as_str() {
                    "--settings" => options.settings = serde_json::from_str(&value()?)?,
                    "--format" => options.bits = bits(&value()?)?,
                    "--restart-at" => options.restart_at = Some(value()?.parse()?),
                    "--expect" => options.expect = Some(value()?.into()),
                    "--tolerance" => options.tolerance = value()?.parse()?,
                    "--fuel" => options.fuel = value()?.parse()?,
                    "--fuel-per-tick" => options.fuel_per_tick = true,
                    other => bail!("unknown option {other}"),
                }
            }
            let host = engine::Host::load(&engine::engine()?, &component)?;
            replay::run(&host, &readings, &options)
        }
        "pin" => {
            let graph: PathBuf = args.next().context("give the graph's .json file")?.into();
            let mut library = PathBuf::from("dist");
            while let Some(flag) = args.next() {
                match flag.as_str() {
                    "--library" => library = args.next().context("--library needs a value")?.into(),
                    other => bail!("unknown option {other}"),
                }
            }
            let pinned = record::pin(&graph, &library)?;
            println!("{}", serde_json::to_string_pretty(&pinned)?);
            Ok(())
        }
        "record" => {
            let graph: PathBuf = args.next().context("give the graph's .json file")?.into();
            let readings: PathBuf = args.next().context("give the readings CSV")?.into();
            let mut options = record::Options::default();
            while let Some(flag) = args.next() {
                let mut value = || args.next().with_context(|| format!("{flag} needs a value"));
                match flag.as_str() {
                    "--library" => options.library = value()?.into(),
                    "--fuel" => options.fuel = value()?.parse()?,
                    "--format" => options.bits = bits(&value()?)?,
                    "--expect" => options.expect = Some(value()?.into()),
                    "--tolerance" => options.tolerance = value()?.parse()?,
                    "--keyframes" => options.keyframes = Some(value()?.into()),
                    "--every" => options.every = Some(value()?.parse()?),
                    "--from" => options.from = value()?.parse()?,
                    "--to" => options.to = Some(value()?.parse()?),
                    "--host-calls" => options.host_calls = true,
                    other => bail!("unknown option {other}"),
                }
            }
            let loaded = record::load(&graph, &options.library)?;
            record::record(&loaded, &readings, &options)
        }
        "stream" => {
            let graph: PathBuf = args.next().context("give the graph's .json file")?.into();
            let mut options = stream::Options::default();
            while let Some(flag) = args.next() {
                let mut value = || args.next().with_context(|| format!("{flag} needs a value"));
                match flag.as_str() {
                    "--library" => options.library = value()?.into(),
                    "--fuel" => options.fuel = value()?.parse()?,
                    "--format" => options.bits = bits(&value()?)?,
                    "--restore" => options.restore = Some(value()?.into()),
                    other => bail!("unknown option {other}"),
                }
            }
            let loaded = record::load(&graph, &options.library)?;
            stream::stream(&loaded, &options)
        }
        other => bail!("unknown command {other}; use describe, replay, pin, record or stream"),
    }
}
