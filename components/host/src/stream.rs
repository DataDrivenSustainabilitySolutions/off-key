//! Run a component graph live, reading JSON ticks from stdin and writing each
//! stepped tick's ports to stdout.
//!
//! Each line on stdin is one of:
//! - `{"time": <ms>, "inputs": {"<input_id>": [<number|null>, ...]}}`
//! - `{"command": "snapshot"}`
//! - `{"command": "quit"}`
//!
//! Output lines are flushed immediately after each command so a parent process
//! (such as RADAR) can step a warm Wasmtime graph with low latency and snapshot
//! or restore its exact state across restarts.

use std::io::{self, BufRead, Write};
use std::path::PathBuf;

use serde_json::{Map, Value, json};
use wasmtime::error::{Context, Result, bail};

use crate::engine::PortValue;
use crate::record::{Keyframe, Loaded, Readings, Run};

pub struct Options {
    pub library: PathBuf,
    pub fuel: u64,
    pub bits: bool,
    pub restore: Option<PathBuf>,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            library: PathBuf::from("dist"),
            fuel: 10_000_000,
            bits: false,
            restore: None,
        }
    }
}

pub fn stream(loaded: &Loaded, options: &Options) -> Result<()> {
    let mut run = match &options.restore {
        Some(path) => {
            let text = std::fs::read_to_string(path)
                .with_context(|| format!("cannot read keyframe {}", path.display()))?;
            let line = text
                .lines()
                .rev()
                .find(|line| !line.trim().is_empty())
                .with_context(|| format!("keyframe file {} is empty", path.display()))?;
            let keyframe = Keyframe::parse(line)?;
            Run::restore(loaded, options.fuel, &keyframe)?
        }
        None => Run::start(loaded, options.fuel)?,
    };

    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut out = io::BufWriter::new(stdout.lock());
    let mut tick_count: usize = 0;
    let mut last_time: i64 = 0;

    for raw in stdin.lock().lines() {
        let line = raw.context("failed to read stdin")?;
        if line.trim().is_empty() {
            continue;
        }
        let message: Value = serde_json::from_str(&line).context("invalid JSON line on stdin")?;
        let object = message
            .as_object()
            .context("each stdin line must be a JSON object")?;

        if let Some(command) = object.get("command").and_then(Value::as_str) {
            match command {
                "snapshot" => {
                    let keyframe = run
                        .keyframe(tick_count, last_time, String::new(), options.fuel)
                        .map_err(|stopped| {
                            let _ = writeln!(out, "{}", stopped.json());
                            let _ = out.flush();
                            wasmtime::Error::msg(stopped.reason)
                        })?;
                    writeln!(out, "{}", json!({"snapshot": keyframe.json()}))?;
                    out.flush()?;
                    continue;
                }
                "quit" => break,
                other => bail!("unknown stream command {other:?}"),
            }
        }

        let time = object
            .get("time")
            .and_then(Value::as_i64)
            .context("a tick needs an integer \"time\" in milliseconds")?;
        let inputs = parse_inputs(loaded, object.get("inputs"))?;
        let readings = Readings {
            times: vec![time],
            inputs,
        };
        let line = run.step(&readings, 0, options.bits).map_err(|stopped| {
            let _ = writeln!(out, "{}", stopped.json());
            let _ = out.flush();
            wasmtime::Error::msg(stopped.reason)
        })?;
        writeln!(out, "{line}")?;
        out.flush()?;
        tick_count += 1;
        last_time = time;
    }
    Ok(())
}

fn parse_inputs(loaded: &Loaded, raw: Option<&Value>) -> Result<Vec<Vec<Vec<Option<PortValue>>>>> {
    let empty = Map::new();
    let provided = match raw {
        None | Some(Value::Null) => &empty,
        Some(Value::Object(map)) => map,
        Some(_) => bail!("\"inputs\" must be a JSON object"),
    };
    let mut inputs = Vec::with_capacity(loaded.layout.inputs.len());
    for input in &loaded.layout.inputs {
        let mut lanes = vec![None; input.columns.len()];
        if let Some(value) = provided.get(&input.id) {
            let array = value
                .as_array()
                .with_context(|| format!("input {:?} must be an array", input.id))?;
            if array.len() != input.columns.len() {
                bail!(
                    "input {:?} expects {} lane(s), got {}",
                    input.id,
                    input.columns.len(),
                    array.len()
                );
            }
            for (lane, cell) in lanes.iter_mut().zip(array) {
                *lane = match cell {
                    Value::Null => None,
                    Value::Number(n) => {
                        let f = n.as_f64().context("input number is out of range")?;
                        if f.is_finite() {
                            Some(PortValue::Number(f))
                        } else {
                            None
                        }
                    }
                    _ => bail!("input {:?} values must be numbers or null", input.id),
                };
            }
        }
        inputs.push(vec![lanes]);
    }
    Ok(inputs)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_options_match_record_defaults() {
        let options = Options::default();
        assert_eq!(options.library, PathBuf::from("dist"));
        assert_eq!(options.fuel, 10_000_000);
        assert!(!options.bits);
        assert!(options.restore.is_none());
    }

    #[test]
    fn parse_inputs_rejects_wrong_type() {
        let err = crate::record::load(
            std::path::Path::new("../fixtures/graphs/smooth-then-spike.json"),
            std::path::Path::new("../dist"),
        );
        if let Ok(loaded) = err {
            let bad = json!(42);
            assert!(parse_inputs(&loaded, Some(&bad)).is_err());
        }
    }
}
