//! Replay recorded readings through one component and write every output.

use crate::engine::{
    Card, Host, PortType, PortValue, Role, Setting, SettingKind, SettingValue, Shape, Tick,
};
use serde_json::{Map, Value, json};
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::Instant;
use wasmtime::error::{Context, Result, bail};

pub struct Options {
    /// Settings by name, as JSON values.
    pub settings: Map<String, Value>,
    /// Write numbers as their 64-bit patterns, to compare runs exactly.
    pub bits: bool,
    /// Snapshot after this many ticks and go on from a restored instance.
    pub restart_at: Option<usize>,
    /// Compare with these outputs instead of writing them.
    pub expect: Option<PathBuf>,
    /// The relative difference a number may have from the expected one.
    pub tolerance: f64,
    /// Fuel one call may burn before the component is stopped.
    pub fuel: u64,
    /// Add the fuel each tick's step burned to its line.
    pub fuel_per_tick: bool,
}

impl Default for Options {
    fn default() -> Self {
        Options {
            settings: Map::new(),
            bits: false,
            restart_at: None,
            expect: None,
            tolerance: 1e-9,
            fuel: 10_000_000,
            fuel_per_tick: false,
        }
    }
}

pub fn run(host: &Host, readings: &Path, options: &Options) -> Result<()> {
    let card = host.card().clone();
    let settings = settings(&card, &options.settings)?;
    let ticks = read_ticks(&card, readings)?;
    let expected = match &options.expect {
        Some(path) => Some(read_expected(path)?),
        None => None,
    };

    if let Some(at) = options.restart_at
        && at >= ticks.len()
    {
        bail!(
            "--restart-at {at} is past the last of {} ticks",
            ticks.len()
        );
    }
    if options.fuel_per_tick && options.expect.is_some() {
        bail!("--fuel-per-tick writes lines, so it cannot be used with --expect");
    }
    if options.bits && options.expect.is_some() {
        bail!("--expect compares numbers, so it cannot be used with --format bits");
    }
    let mut running = host.init(&settings, options.fuel)?;
    let mut out = BufWriter::new(std::io::stdout().lock());
    let started = Instant::now();
    let (mut most_fuel, mut mismatches) = (0u64, 0usize);
    for (index, tick) in ticks.iter().enumerate() {
        if options.restart_at == Some(index) {
            let snapshot = running.snapshot()?;
            running = host.restore(&settings, &snapshot, options.fuel)?;
        }
        let outputs = running
            .step(tick)
            .with_context(|| format!("at tick {index} (time {})", tick.time))?;
        let used = running.used();
        most_fuel = most_fuel.max(used);
        let mut line = outputs_json(&card, tick.time, &outputs, options.bits)?;
        if options.fuel_per_tick {
            line["fuel"] = json!(used);
        }
        match &expected {
            Some(expected) => {
                let Some(want) = expected.get(index) else {
                    bail!("the expected outputs end before tick {index}");
                };
                if let Some(difference) = differs(want, &line, options.tolerance) {
                    mismatches += 1;
                    if mismatches <= 5 {
                        eprintln!("tick {index} (time {}): {difference}", tick.time);
                        eprintln!("  expected {want}");
                        eprintln!("  got      {line}");
                    }
                }
            }
            None => writeln!(out, "{line}")?,
        }
    }
    out.flush()?;
    let elapsed = started.elapsed();
    eprintln!(
        "{} ticks in {:.1} ms ({:.2} µs a tick), at most {most_fuel} fuel a tick",
        ticks.len(),
        elapsed.as_secs_f64() * 1e3,
        elapsed.as_secs_f64() * 1e6 / ticks.len().max(1) as f64,
    );
    if let Some(expected) = &expected {
        if expected.len() != ticks.len() {
            bail!(
                "expected {} ticks, replayed {}",
                expected.len(),
                ticks.len()
            );
        }
        if mismatches > 0 {
            bail!(
                "{mismatches} of {} ticks differ from the expected outputs",
                ticks.len()
            );
        }
        eprintln!("all {} ticks match the expected outputs", ticks.len());
    }
    Ok(())
}

/// Settings from JSON, typed by the card. The component checks the ranges.
pub fn settings(card: &Card, given: &Map<String, Value>) -> Result<Vec<Setting>> {
    given
        .iter()
        .map(|(name, value)| {
            let Some(spec) = card.settings.iter().find(|spec| &spec.name == name) else {
                let known: Vec<_> = card
                    .settings
                    .iter()
                    .map(|spec| spec.name.as_str())
                    .collect();
                bail!(
                    "there is no setting called {name:?}; the card has {}",
                    known.join(", ")
                );
            };
            let value = match (&spec.kind, value) {
                (SettingKind::Integer(_), Value::Number(n)) if n.is_i64() => {
                    SettingValue::Integer(n.as_i64().unwrap())
                }
                (SettingKind::Number(_), Value::Number(n)) => {
                    SettingValue::Number(n.as_f64().unwrap())
                }
                (SettingKind::Boolean(_), Value::Bool(b)) => SettingValue::Boolean(*b),
                (SettingKind::Choice(_), Value::String(s)) => SettingValue::Choice(s.clone()),
                _ => bail!("{name} has the wrong kind of value: {value}"),
            };
            Ok(Setting {
                name: name.clone(),
                value,
            })
        })
        .collect()
}

fn read_ticks(card: &Card, path: &Path) -> Result<Vec<Tick>> {
    let text =
        std::fs::read_to_string(path).with_context(|| format!("cannot read {}", path.display()))?;
    let mut lines = text.lines();
    let header: Vec<&str> = lines
        .next()
        .context("the CSV is empty")?
        .split(',')
        .collect();
    if header.first() != Some(&"time") {
        bail!("the CSV's first column must be time");
    }
    let mut columns = Vec::new();
    for port in &card.inputs {
        let Some(column) = header.iter().position(|name| *name == port.name) else {
            bail!("the CSV has no column for input {:?}", port.name);
        };
        if !matches!(
            port.port_type,
            PortType::Value | PortType::Features | PortType::Score | PortType::PValue
        ) {
            bail!(
                "input {:?} does not carry numbers; replay it from a pipeline",
                port.name
            );
        }
        columns.push(column);
    }
    lines
        .enumerate()
        .filter(|(_, line)| !line.is_empty())
        .map(|(row, line)| {
            let cells: Vec<&str> = line.split(',').collect();
            if cells.len() != header.len() {
                bail!(
                    "row {} has {} cells; the header has {}",
                    row + 2,
                    cells.len(),
                    header.len()
                );
            }
            let time = cells[0]
                .parse::<i64>()
                .with_context(|| format!("row {}: bad time", row + 2))?;
            let inputs = columns
                .iter()
                .map(|&column| match cells[column] {
                    "" => Ok(None),
                    cell => cell
                        .parse::<f64>()
                        .map(|x| Some(PortValue::Number(x)))
                        .with_context(|| format!("row {}: {cell:?} is not a number", row + 2)),
                })
                .collect::<Result<_>>()?;
            Ok(Tick { time, inputs })
        })
        .collect()
}

fn number(x: f64, bits: bool) -> Value {
    if bits {
        json!(format!("{:016x}", x.to_bits()))
    } else if x.is_finite() {
        json!(x)
    } else {
        json!(x.to_string())
    }
}

/// A port's value as JSON: a number, a list of numbers, an event or alarm
/// object, or null.
pub fn value_json(value: &Option<PortValue>, bits: bool) -> Value {
    match value {
        None => Value::Null,
        Some(PortValue::Number(x)) => number(*x, bits),
        Some(PortValue::Vector(xs)) => xs.iter().map(|x| number(*x, bits)).collect(),
        Some(PortValue::Event(event)) => {
            json!({"reason": event.reason, "strength": number(event.strength, bits)})
        }
        Some(PortValue::Alarm(alarm)) => json!({
            "reason": alarm.event.reason,
            "strength": number(alarm.event.strength, bits),
            "evidence_from": alarm.evidence_from,
            "evidence_to": alarm.evidence_to,
        }),
    }
}

fn outputs_json(
    card: &Card,
    time: i64,
    outputs: &[Option<PortValue>],
    bits: bool,
) -> Result<Value> {
    let mut map = Map::new();
    for (port, value) in card.outputs.iter().zip(outputs) {
        map.insert(port.name.clone(), value_json(value, bits));
    }
    Ok(json!({"time": time, "outputs": map}))
}

pub fn read_expected(path: &Path) -> Result<Vec<Value>> {
    std::fs::read_to_string(path)
        .with_context(|| format!("cannot read {}", path.display()))?
        .lines()
        .filter(|line| !line.is_empty())
        .map(|line| serde_json::from_str(line).context("an expected line is not JSON"))
        .collect()
}

/// Where two output lines differ, if they do. Numbers may differ by the
/// relative tolerance. An event's reason is compared only where the
/// expected line has one.
fn differs(want: &Value, got: &Value, tolerance: f64) -> Option<String> {
    if want["time"] != got["time"] {
        return Some(format!(
            "time: expected {}, got {}",
            want["time"], got["time"]
        ));
    }
    differs_at("outputs", &want["outputs"], &got["outputs"], tolerance)
}

/// Where two JSON values differ, if they do, as for [`differs`].
pub fn differs_at(path: &str, want: &Value, got: &Value, tolerance: f64) -> Option<String> {
    fn walk(path: &str, want: &Value, got: &Value, tolerance: f64) -> Option<String> {
        match (want, got) {
            (Value::Number(a), Value::Number(b)) => {
                let (a, b) = (a.as_f64().unwrap(), b.as_f64().unwrap());
                let scale = a.abs().max(b.abs()).max(1.0);
                ((a - b).abs() > tolerance * scale).then(|| format!("{path}: {a} is not {b}"))
            }
            (Value::Object(a), Value::Object(b)) => {
                if let Some(key) = b
                    .keys()
                    .find(|key| !a.contains_key(*key) && *key != "reason")
                {
                    return Some(format!("{path}.{key} is not expected"));
                }
                a.iter().find_map(|(key, value)| match b.get(key) {
                    Some(other) => walk(&format!("{path}.{key}"), value, other, tolerance),
                    None => Some(format!("{path}.{key} is missing")),
                })
            }
            (Value::Array(a), Value::Array(b)) if a.len() == b.len() => a
                .iter()
                .zip(b)
                .enumerate()
                .find_map(|(i, (x, y))| walk(&format!("{path}[{i}]"), x, y, tolerance)),
            (a, b) if a == b => None,
            (a, b) => Some(format!("{path}: expected {a}, got {b}")),
        }
    }
    walk(path, want, got, tolerance)
}

/// The card as JSON, for people and agents to read.
pub fn card_json(card: &Card) -> Value {
    let ports = |ports: &[crate::engine::Port]| -> Vec<Value> {
        ports
            .iter()
            .map(|port| {
                json!({
                    "name": port.name,
                    "description": port.description,
                    "type": crate::graph::type_name(port.port_type),
                    "shape": match port.shape { Shape::PerFeature => "per-feature", Shape::Joint => "joint" },
                })
            })
            .collect()
    };
    let settings: Vec<Value> = card
        .settings
        .iter()
        .map(|spec| {
            let kind = match &spec.kind {
                SettingKind::Integer(r) => {
                    json!({"integer": {"min": r.min, "max": r.max, "default": r.default}})
                }
                SettingKind::Number(r) => {
                    json!({"number": {"min": r.min, "max": r.max, "default": r.default}})
                }
                SettingKind::Boolean(default) => json!({"boolean": {"default": default}}),
                SettingKind::Choice(c) => {
                    json!({"choice": {"options": c.options, "default": c.default}})
                }
            };
            json!({"name": spec.name, "description": spec.description, "kind": kind})
        })
        .collect();
    json!({
        "title": card.title,
        "description": card.description,
        "role": match card.role {
            Role::Transform => "transform",
            Role::Model => "model",
            Role::Calibrator => "calibrator",
            Role::Rule => "rule",
            Role::PostProcessing => "post-processing",
        },
        "category": card.category,
        "version": card.version,
        "inputs": ports(&card.inputs),
        "outputs": ports(&card.outputs),
        "settings": settings,
        "learns": card.learns,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_numbers_read_back_to_the_bit() {
        // The default serde_json parser reads this one unit in the last place off.
        let value: Value = serde_json::from_str("0.49230173227797236").unwrap();
        assert_eq!(
            value.as_f64().unwrap().to_bits(),
            0.49230173227797236f64.to_bits()
        );
    }
}
