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

use crate::builtin_remote::StdioHostCaller;
use crate::engine::PortValue;
use crate::record::{HOST_VERSION, KEYFRAMES_FORMAT, Keyframe, Loaded, Readings, Run};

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
    let stdin = io::stdin();
    let stdout = io::stdout();
    let out = io::BufWriter::new(stdout.lock());
    stream_io(loaded, options, stdin.lock(), out)
}

pub fn stream_io<R: BufRead, W: Write>(
    loaded: &Loaded,
    options: &Options,
    mut reader: R,
    mut out: W,
) -> Result<()> {
    let (mut run, mut tick_count, mut last_time) = match &options.restore {
        Some(path) => {
            let text = std::fs::read_to_string(path)
                .with_context(|| format!("cannot read keyframe {}", path.display()))?;
            let keyframe = parse_restore_text(&text, &loaded.graph.digest)?;
            let run = Run::restore(loaded, options.fuel, &keyframe)?;
            (run, keyframe.tick, keyframe.time)
        }
        None => (Run::start(loaded, options.fuel)?, 0usize, 0i64),
    };

    let mut line = String::new();
    loop {
        line.clear();
        let bytes = reader
            .read_line(&mut line)
            .context("failed to read stdin")?;
        if bytes == 0 {
            break;
        }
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
        let step_result = {
            let mut caller = StdioHostCaller::new(&mut reader, &mut out);
            run.step_with_caller(&readings, 0, options.bits, &mut caller)
        };
        let output_line = step_result.map_err(|mut stopped| {
            stopped.tick = tick_count;
            let _ = writeln!(out, "{}", stopped.json());
            let _ = out.flush();
            wasmtime::Error::msg(stopped.reason)
        })?;
        writeln!(out, "{output_line}")?;
        out.flush()?;
        tick_count += 1;
        last_time = time;
    }
    Ok(())
}

fn parse_restore_text(text: &str, graph: &str) -> Result<Keyframe> {
    let lines: Vec<&str> = text
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    if lines.is_empty() {
        bail!("keyframe file is empty");
    }
    if lines.len() >= 2 {
        #[derive(serde::Deserialize)]
        struct Header {
            format: String,
            graph: String,
            host: String,
        }
        let head: Header =
            serde_json::from_str(lines[0]).context("cannot read keyframes header")?;
        if head.format != KEYFRAMES_FORMAT {
            bail!(
                "the keyframes file is {:?}, not {KEYFRAMES_FORMAT}",
                head.format
            );
        }
        if head.graph != graph || head.host != HOST_VERSION {
            bail!(
                "the keyframes are of graph {} on host {}; this is graph {graph} on host {HOST_VERSION}",
                head.graph,
                head.host
            );
        }
    }
    Keyframe::parse(lines[lines.len() - 1])
}

fn parse_inputs(loaded: &Loaded, raw: Option<&Value>) -> Result<Vec<Vec<Vec<Option<PortValue>>>>> {
    let empty = Map::new();
    let provided = match raw {
        None | Some(Value::Null) => &empty,
        Some(Value::Object(map)) => map,
        Some(_) => bail!("\"inputs\" must be a JSON object"),
    };
    for key in provided.keys() {
        if !loaded.layout.inputs.iter().any(|input| &input.id == key) {
            bail!("unknown input {key:?}");
        }
    }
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
    fn parse_restore_text_validates_header_and_parses_single_line() {
        let keyframe_line = json!({"tick": 7, "time": 7000, "readings": "", "nodes": {}});
        let single = parse_restore_text(&keyframe_line.to_string(), "sha256:g").unwrap();
        assert_eq!(single.tick, 7);
        assert_eq!(single.time, 7000);

        let good_header = json!({
            "format": KEYFRAMES_FORMAT,
            "graph": "sha256:g",
            "host": HOST_VERSION,
            "every": 250,
        });
        let two_line = format!("{good_header}\n{keyframe_line}\n");
        let parsed = parse_restore_text(&two_line, "sha256:g").unwrap();
        assert_eq!(parsed.tick, 7);

        let wrong_graph = parse_restore_text(&two_line, "sha256:other").unwrap_err();
        assert!(wrong_graph.to_string().contains("sha256:other"));
    }

    #[test]
    fn parse_inputs_rejects_wrong_type_and_unknown_input() {
        let err = crate::record::load(
            std::path::Path::new("../fixtures/graphs/smooth-then-spike.json"),
            std::path::Path::new("../dist"),
        );
        if let Ok(loaded) = err {
            let bad = json!(42);
            assert!(parse_inputs(&loaded, Some(&bad)).is_err());

            let unknown = json!({"no_such_input": [1.0]});
            let msg = parse_inputs(&loaded, Some(&unknown))
                .unwrap_err()
                .to_string();
            assert!(msg.contains("unknown input"));
        }
    }
}
