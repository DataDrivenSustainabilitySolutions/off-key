//! Runs Aberration components under Wasmtime.
//!
//! ```text
//! aberration-host describe <component.wasm>
//! aberration-host replay <component.wasm> <readings.csv> [--settings JSON]
//!     [--format json|bits] [--restart-at N] [--expect outputs.jsonl] [--tolerance T]
//! ```
//!
//! A replay reads a CSV whose header is `time` and one column per input port,
//! named as on the card; an empty cell is no value that tick. It writes one
//! JSON line per tick with each output port's value or null.

mod engine;
mod replay;

use std::path::PathBuf;
use wasmtime::error::{Context, Result, bail};

fn main() {
    if let Err(error) = run() {
        eprintln!("{error:#}");
        std::process::exit(1);
    }
}

fn run() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let command = args.next().context("say what to do: describe or replay")?;
    let component: PathBuf = args
        .next()
        .context("give the component's .wasm file")?
        .into();
    match command.as_str() {
        "describe" => {
            let host = engine::Host::load(&component)?;
            println!(
                "{}",
                serde_json::to_string_pretty(&replay::card_json(host.card()))?
            );
            Ok(())
        }
        "replay" => {
            let readings: PathBuf = args.next().context("give the readings CSV")?.into();
            let mut options = replay::Options::default();
            while let Some(flag) = args.next() {
                let mut value = || args.next().with_context(|| format!("{flag} needs a value"));
                match flag.as_str() {
                    "--settings" => options.settings = serde_json::from_str(&value()?)?,
                    "--format" => {
                        options.bits = match value()?.as_str() {
                            "bits" => true,
                            "json" => false,
                            other => bail!("--format is json or bits, not {other}"),
                        }
                    }
                    "--restart-at" => options.restart_at = Some(value()?.parse()?),
                    "--expect" => options.expect = Some(value()?.into()),
                    "--tolerance" => options.tolerance = value()?.parse()?,
                    "--fuel" => options.fuel = value()?.parse()?,
                    other => bail!("unknown option {other}"),
                }
            }
            let host = engine::Host::load(&component)?;
            replay::run(&host, &readings, &options)
        }
        other => bail!("unknown command {other}; use describe or replay"),
    }
}
