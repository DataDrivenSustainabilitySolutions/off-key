//! Run a graph of components on recorded readings and record every port at
//! every tick, as `aberration.recording/1`.

use crate::engine::{self, Card, Host, Port, PortType, PortValue, Running, Setting, Shape, Tick};
use crate::graph::{self, Graph, Kind, Layout, Width};
use crate::replay::{differs_at, read_expected, settings, value_json};
use serde_json::{Map, Value, json};
use std::collections::HashMap;
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::Instant;
use wasmtime::error::{Context, Result, bail, format_err};

pub const FORMAT: &str = "aberration.recording/1";
pub const HOST_VERSION: &str = env!("CARGO_PKG_VERSION");

pub struct Options {
    /// Where the components are: `name.wasm` for each `name@version`.
    pub library: PathBuf,
    /// Fuel one call of one instance may burn before it is stopped.
    pub fuel: u64,
    /// Write numbers as their 64-bit patterns, to compare runs exactly.
    pub bits: bool,
    /// Compare with this recording instead of writing one.
    pub expect: Option<PathBuf>,
    /// The relative difference a number may have from the expected one.
    pub tolerance: f64,
    /// The keyframes file: written with `every`, read with `from`.
    pub keyframes: Option<PathBuf>,
    /// Snapshot every node every this many ticks.
    pub every: Option<usize>,
    /// The first and last tick to record, counted from 0 in the readings.
    pub from: usize,
    pub to: Option<usize>,
}

impl Default for Options {
    fn default() -> Self {
        Options {
            library: PathBuf::from("dist"),
            fuel: 10_000_000,
            bits: false,
            expect: None,
            tolerance: 1e-9,
            keyframes: None,
            every: None,
            from: 0,
            to: None,
        }
    }
}

/// A graph whose components are loaded and whose wires fit.
pub struct Loaded {
    pub graph: Graph,
    pub layout: Layout,
    /// The loaded components; `uses[n]` is the one graph node `n` runs.
    hosts: Vec<Host>,
    uses: Vec<usize>,
    /// Each graph node's settings, typed by its card.
    settings: Vec<Vec<Setting>>,
}

fn problems(heading: &str, problems: Vec<String>) -> wasmtime::Error {
    let list: Vec<String> = problems.iter().map(|p| format!("- {p}")).collect();
    format_err!("{heading}:\n{}", list.join("\n"))
}

fn read_graph(path: &Path) -> Result<Graph> {
    let text =
        std::fs::read_to_string(path).with_context(|| format!("cannot read {}", path.display()))?;
    Graph::parse(&text).map_err(|error| format_err!("{error}"))
}

/// `name@version` split, or a problem in plain words. A name is lowercase
/// letters, digits and dashes, so it can only name a file in the library.
fn named(component: &str) -> Result<(&str, &str), String> {
    match component.split_once('@') {
        Some((name, version))
            if !name.is_empty()
                && !version.is_empty()
                && name
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-') =>
        {
            Ok((name, version))
        }
        _ => Err(format!(
            "{component:?} does not name a component as name@version, with a name of lowercase letters, digits and dashes"
        )),
    }
}

/// Read and compile a library file, giving it with its digest.
fn compile(engine: &wasmtime::Engine, file: &Path) -> Result<(Host, String), String> {
    let bytes =
        std::fs::read(file).map_err(|error| format!("cannot read {}: {error}", file.display()))?;
    let host = Host::compile(engine, &bytes)
        .map_err(|error| format!("{} is not a usable component: {error:#}", file.display()))?;
    check_card(host.card())?;
    Ok((host, graph::sha256(&bytes)))
}

/// A card the graph can wire: port names unique on each side, non-empty,
/// and without the `.` that separates node and port.
fn check_card(card: &Card) -> Result<(), String> {
    for (side, ports) in [("input", &card.inputs), ("output", &card.outputs)] {
        for (i, port) in ports.iter().enumerate() {
            if port.name.is_empty() || port.name.contains('.') {
                return Err(format!(
                    "its card has an {side} port {:?}; a port name must be non-empty and have no \".\"",
                    port.name
                ));
            }
            if ports[..i].iter().any(|other| other.name == port.name) {
                return Err(format!(
                    "its card has two {side} ports called {:?}",
                    port.name
                ));
            }
        }
    }
    Ok(())
}

/// Fill in every node's digest from the library, checking each version.
pub fn pin(path: &Path, library: &Path) -> Result<Graph> {
    let mut graph = read_graph(path)?;
    let engine = engine::engine()?;
    let mut found = Vec::new();
    for node in &mut graph.nodes {
        let pinned = (|| -> Result<String, String> {
            let (name, version) = named(&node.component)?;
            let file = library.join(format!("{name}.wasm"));
            let (host, digest) = compile(&engine, &file)?;
            if host.card().version != version {
                return Err(format!(
                    "{} is version {}, not {version}",
                    file.display(),
                    host.card().version
                ));
            }
            Ok(digest)
        })();
        match pinned {
            Ok(digest) => node.digest = Some(digest),
            Err(problem) => found.push(format!("{}: {problem}", node.id)),
        }
    }
    if !found.is_empty() {
        return Err(problems("the graph cannot be pinned", found));
    }
    Ok(graph)
}

pub fn load(path: &Path, library: &Path) -> Result<Loaded> {
    let graph = read_graph(path)?;
    let engine = engine::engine()?;
    let mut hosts: Vec<Host> = Vec::new();
    // Each library file once, with the digest of the bytes that were compiled.
    let mut by_file: HashMap<PathBuf, (usize, String)> = HashMap::new();
    let mut uses = Vec::new();
    let mut found = Vec::new();
    for node in &graph.nodes {
        let loaded = (|| -> Result<usize, String> {
            let (name, version) = named(&node.component)?;
            let Some(digest) = &node.digest else {
                return Err(format!(
                    "{} names no digest; pin the graph with `aberration-host pin`",
                    node.component
                ));
            };
            let file = library.join(format!("{name}.wasm"));
            if !by_file.contains_key(&file) {
                let (host, actual) = compile(&engine, &file)?;
                hosts.push(host);
                by_file.insert(file.clone(), (hosts.len() - 1, actual));
            }
            let (index, actual) = &by_file[&file];
            if actual != digest {
                return Err(format!(
                    "{} is {actual}, but the graph pins {digest}",
                    file.display()
                ));
            }
            let index = *index;
            if hosts[index].card().version != version {
                return Err(format!(
                    "{name} is version {}, not {version}",
                    hosts[index].card().version
                ));
            }
            Ok(index)
        })();
        match loaded {
            Ok(index) => uses.push(index),
            Err(problem) => found.push(format!("{}: {problem}", node.id)),
        }
    }
    if !found.is_empty() {
        return Err(problems("the graph's components cannot be loaded", found));
    }
    let cards: Vec<Card> = uses.iter().map(|&i| hosts[i].card().clone()).collect();
    let layout =
        graph::lay_out(&graph, &cards).map_err(|found| problems("the graph cannot run", found))?;
    let mut node_settings = Vec::new();
    let mut found = Vec::new();
    for (node, card) in graph.nodes.iter().zip(&cards) {
        match settings(card, &node.settings) {
            Ok(settings) => node_settings.push(settings),
            Err(error) => found.push(format!("{}: {error}", node.id)),
        }
    }
    if !found.is_empty() {
        return Err(problems("the graph's settings do not fit", found));
    }
    Ok(Loaded {
        graph,
        layout,
        hosts,
        uses,
        settings: node_settings,
    })
}

/// What flows on one wire during one tick.
#[derive(Clone, Debug)]
enum Flow {
    /// One value or none per feature.
    Lanes(Vec<Option<PortValue>>),
    /// A joint features output: a vector, or none.
    Vector(Option<Vec<f64>>),
}

impl Flow {
    fn empty(kind: &Kind) -> Flow {
        match kind.width {
            Width::Lanes(n) => Flow::Lanes(vec![None; n]),
            Width::Vector => Flow::Vector(None),
        }
    }

    fn json(&self, bits: bool) -> Value {
        match self {
            Flow::Lanes(lanes) if lanes.len() == 1 => value_json(&lanes[0], bits),
            Flow::Lanes(lanes) => lanes.iter().map(|lane| value_json(lane, bits)).collect(),
            Flow::Vector(None) => Value::Null,
            Flow::Vector(Some(xs)) => value_json(&Some(PortValue::Vector(xs.clone())), bits),
        }
    }
}

/// What input port `port` of instance `instance` sees of a wire.
fn feed(port: &Port, flow: &Flow, instance: usize) -> Option<PortValue> {
    match (port.shape, flow) {
        (Shape::PerFeature, Flow::Lanes(lanes)) => {
            lanes[if lanes.len() == 1 { 0 } else { instance }].clone()
        }
        (Shape::Joint, Flow::Lanes(lanes)) if port.port_type == PortType::Features => lanes
            .iter()
            .map(|lane| match lane {
                Some(PortValue::Number(x)) => Some(*x),
                _ => None,
            })
            .collect::<Option<Vec<f64>>>()
            .map(PortValue::Vector),
        (Shape::Joint, Flow::Lanes(lanes)) => lanes[0].clone(),
        (Shape::Joint, Flow::Vector(vector)) => vector.clone().map(PortValue::Vector),
        (Shape::PerFeature, Flow::Vector(_)) => None,
    }
}

/// Whether a value is what an output port gives, with every number finite.
/// The host checks this itself: a component's code is not trusted.
fn carries(port: &Port, value: &PortValue) -> Result<(), String> {
    let joint_features = port.port_type == PortType::Features && port.shape == Shape::Joint;
    let finite = |x: f64, what: &str| {
        if x.is_finite() {
            Ok(())
        } else {
            Err(format!(
                "it gave {x} as {what} on {}; every number must be finite",
                port.name
            ))
        }
    };
    match (port.port_type, value) {
        (_, PortValue::Vector(xs)) if joint_features => {
            xs.iter().try_for_each(|&x| finite(x, "a feature"))
        }
        (PortType::PValue, PortValue::Number(x)) => {
            finite(*x, "a p-value")?;
            if (0.0..=1.0).contains(x) {
                Ok(())
            } else {
                Err(format!(
                    "it gave {x} on {}, a p-value, which must lie in 0 to 1",
                    port.name
                ))
            }
        }
        (PortType::Value | PortType::Features | PortType::Score, PortValue::Number(x))
            if !joint_features =>
        {
            finite(*x, "a number")
        }
        (PortType::Event, PortValue::Event(event)) => finite(event.strength, "a strength"),
        (PortType::Alarm, PortValue::Alarm(alarm)) => finite(alarm.event.strength, "a strength"),
        (port_type, value) => {
            let what = match value {
                PortValue::Number(_) => "a number",
                PortValue::Vector(_) => "a vector",
                PortValue::Event(_) => "an event",
                PortValue::Alarm(_) => "an alarm",
            };
            let shape = if joint_features { " as a vector" } else { "" };
            Err(format!(
                "it gave {what} on {}, which carries {}{shape}",
                port.name,
                graph::type_name(port_type)
            ))
        }
    }
}

/// The readings for each graph input, one entry per tick.
pub struct Readings {
    times: Vec<i64>,
    /// `inputs[i][t]`: graph input `i` at tick `t`.
    inputs: Vec<Vec<Vec<Option<PortValue>>>>,
}

pub fn read_readings(layout: &Layout, path: &Path) -> Result<Readings> {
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
    for input in &layout.inputs {
        let mut of_input = Vec::new();
        for name in &input.columns {
            let Some(column) = header.iter().position(|cell| cell == name) else {
                bail!("the CSV has no column {name:?} for input {:?}", input.id);
            };
            of_input.push(column);
        }
        columns.push(of_input);
    }
    let mut readings = Readings {
        times: Vec::new(),
        inputs: vec![Vec::new(); layout.inputs.len()],
    };
    for (row, line) in lines.enumerate().filter(|(_, line)| !line.is_empty()) {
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
        if let Some(&last) = readings.times.last()
            && time <= last
        {
            bail!("row {}: time {time} does not come after {last}", row + 2);
        }
        readings.times.push(time);
        for (i, of_input) in columns.iter().enumerate() {
            let lanes = of_input
                .iter()
                .map(|&column| match cells[column] {
                    "" => Ok(None),
                    cell => cell
                        .parse::<f64>()
                        .map(|x| x.is_finite().then_some(PortValue::Number(x)))
                        .with_context(|| format!("row {}: {cell:?} is not a number", row + 2)),
                })
                .collect::<Result<_>>()?;
            readings.inputs[i].push(lanes);
        }
    }
    if readings.times.is_empty() {
        bail!("the CSV has no rows");
    }
    Ok(readings)
}

/// Why a replay stopped at a node.
pub struct Stopped {
    pub node: String,
    pub instance: usize,
    pub tick: usize,
    pub time: i64,
    pub reason: String,
}

impl Stopped {
    fn json(&self) -> Value {
        json!({"failure": {
            "node": self.node,
            "instance": self.instance,
            "tick": self.tick,
            "time": self.time,
            "reason": self.reason,
        }})
    }
}

/// The running graph: every node's instances, in run order.
pub struct Run<'a> {
    loaded: &'a Loaded,
    instances: Vec<Vec<Running>>,
    values: Vec<Flow>,
    /// The most fuel one call of each node used.
    pub most_fuel: Vec<u64>,
}

impl<'a> Run<'a> {
    pub fn start(loaded: &'a Loaded, fuel: u64) -> Result<Run<'a>> {
        let mut instances = Vec::new();
        for node in &loaded.layout.nodes {
            let host = &loaded.hosts[loaded.uses[node.index]];
            let settings = &loaded.settings[node.index];
            let started = (0..node.instances)
                .map(|_| host.init(settings, fuel))
                .collect::<Result<Vec<_>>>()
                .with_context(|| format!("{} cannot start", node.id))?;
            instances.push(started);
        }
        Ok(Run {
            loaded,
            instances,
            values: loaded
                .layout
                .slots
                .iter()
                .map(|(_, kind)| Flow::empty(kind))
                .collect(),
            most_fuel: vec![0; loaded.layout.nodes.len()],
        })
    }

    /// Rebuild every instance from a keyframe's snapshots.
    fn restore(loaded: &'a Loaded, fuel: u64, keyframe: &Keyframe) -> Result<Run<'a>> {
        let mut run = Run::start(loaded, fuel)?;
        for (position, node) in loaded.layout.nodes.iter().enumerate() {
            let Some(snapshots) = keyframe.nodes.get(&node.id) else {
                bail!(
                    "the keyframe at tick {} has no node {}",
                    keyframe.tick,
                    node.id
                );
            };
            if snapshots.len() != node.instances {
                bail!(
                    "the keyframe at tick {} has {} snapshots of {}, which runs {} instances",
                    keyframe.tick,
                    snapshots.len(),
                    node.id,
                    node.instances
                );
            }
            let host = &loaded.hosts[loaded.uses[node.index]];
            let settings = &loaded.settings[node.index];
            run.instances[position] = snapshots
                .iter()
                .map(|snapshot| host.restore(settings, snapshot, fuel))
                .collect::<Result<Vec<_>>>()
                .with_context(|| {
                    format!("{} cannot restore from tick {}", node.id, keyframe.tick)
                })?;
        }
        Ok(run)
    }

    /// Every instance's state, as the keyframe before tick `tick`.
    fn keyframe(&mut self, tick: usize, time: i64) -> Result<Keyframe> {
        let mut nodes = std::collections::BTreeMap::new();
        for (node, instances) in self.loaded.layout.nodes.iter().zip(&mut self.instances) {
            let snapshots = instances
                .iter_mut()
                .map(Running::snapshot)
                .collect::<Result<Vec<_>>>()
                .with_context(|| format!("{} cannot snapshot at tick {tick}", node.id))?;
            nodes.insert(node.id.clone(), snapshots);
        }
        Ok(Keyframe { tick, time, nodes })
    }

    /// Run every node on tick `index` of the readings and give the recording
    /// line, or where it stopped.
    pub fn step(
        &mut self,
        readings: &Readings,
        index: usize,
        bits: bool,
    ) -> Result<Value, Stopped> {
        let layout = &self.loaded.layout;
        let time = readings.times[index];
        for (slot, kind) in layout.slots.iter().enumerate() {
            self.values[slot] = Flow::empty(&kind.1);
        }
        for (i, input) in readings.inputs.iter().enumerate() {
            self.values[i] = Flow::Lanes(input[index].clone());
        }
        for (position, node) in layout.nodes.iter().enumerate() {
            let card = self.loaded.hosts[self.loaded.uses[node.index]].card();
            for (instance, running) in self.instances[position].iter_mut().enumerate() {
                let stopped = |reason: String| Stopped {
                    node: node.id.clone(),
                    instance,
                    tick: index,
                    time,
                    reason,
                };
                let tick = Tick {
                    time,
                    inputs: card
                        .inputs
                        .iter()
                        .zip(&node.inputs)
                        .map(|(port, &slot)| feed(port, &self.values[slot], instance))
                        .collect(),
                };
                let outputs = running.step(&tick);
                self.most_fuel[position] = self.most_fuel[position].max(running.used());
                let outputs = outputs.map_err(|error| stopped(format!("{error:#}")))?;
                for (k, (port, output)) in card.outputs.iter().zip(outputs).enumerate() {
                    if let Some(value) = &output {
                        carries(port, value).map_err(stopped)?;
                    }
                    match &mut self.values[node.outputs + k] {
                        Flow::Lanes(lanes) => lanes[instance] = output,
                        Flow::Vector(vector) => {
                            *vector = match output {
                                Some(PortValue::Vector(xs)) => Some(xs),
                                _ => None,
                            }
                        }
                    }
                }
            }
        }
        let mut ports = Map::new();
        for ((key, _), flow) in layout.slots.iter().zip(&self.values) {
            ports.insert(key.clone(), flow.json(bits));
        }
        Ok(json!({"time": time, "ports": ports}))
    }
}

pub fn header(loaded: &Loaded, readings: &Readings, from: usize, to: usize) -> Value {
    json!({
        "format": FORMAT,
        "graph": loaded.graph.digest,
        "host": HOST_VERSION,
        "from": readings.times[from],
        "to": readings.times[to],
        "ticks": to - from + 1,
    })
}

pub const KEYFRAMES_FORMAT: &str = "aberration.keyframes/1";

/// Every instance's snapshot before one tick, so a replay can start there.
pub struct Keyframe {
    pub tick: usize,
    pub time: i64,
    /// Snapshots by node id, one per instance.
    pub nodes: std::collections::BTreeMap<String, Vec<Vec<u8>>>,
}

impl Keyframe {
    fn json(&self) -> Value {
        use base64::Engine as _;
        let nodes: Map<String, Value> = self
            .nodes
            .iter()
            .map(|(id, snapshots)| {
                let encoded = snapshots
                    .iter()
                    .map(|bytes| {
                        Value::String(base64::engine::general_purpose::STANDARD.encode(bytes))
                    })
                    .collect();
                (id.clone(), Value::Array(encoded))
            })
            .collect();
        json!({"tick": self.tick, "time": self.time, "nodes": nodes})
    }

    fn parse(line: &Value) -> Result<Keyframe> {
        use base64::Engine as _;
        let bad = || format_err!("a keyframe line is not tick, time and nodes: {line}");
        let tick = line["tick"].as_u64().ok_or_else(bad)? as usize;
        let time = line["time"].as_i64().ok_or_else(bad)?;
        let mut nodes = std::collections::BTreeMap::new();
        for (id, snapshots) in line["nodes"].as_object().ok_or_else(bad)? {
            let snapshots = snapshots
                .as_array()
                .ok_or_else(bad)?
                .iter()
                .map(|encoded| {
                    let text = encoded.as_str().ok_or_else(bad)?;
                    base64::engine::general_purpose::STANDARD
                        .decode(text)
                        .map_err(|error| format_err!("a snapshot of {id} is not base64: {error}"))
                })
                .collect::<Result<Vec<_>>>()?;
            nodes.insert(id.clone(), snapshots);
        }
        Ok(Keyframe { tick, time, nodes })
    }
}

/// The nearest keyframe at or before tick `from`, checked to be of this
/// graph, host and readings.
fn nearest_keyframe(
    path: &Path,
    loaded: &Loaded,
    readings: &Readings,
    from: usize,
) -> Result<Option<Keyframe>> {
    let text =
        std::fs::read_to_string(path).with_context(|| format!("cannot read {}", path.display()))?;
    let mut lines = text.lines().filter(|line| !line.is_empty());
    let header: Value = serde_json::from_str(lines.next().context("the keyframes file is empty")?)
        .context("the keyframes header is not JSON")?;
    if header["format"] != KEYFRAMES_FORMAT {
        bail!("{} is not {KEYFRAMES_FORMAT}", path.display());
    }
    if header["graph"] != loaded.graph.digest.as_str() || header["host"] != HOST_VERSION {
        bail!(
            "the keyframes are of graph {} on host {}; this is graph {} on host {HOST_VERSION}",
            header["graph"],
            header["host"],
            loaded.graph.digest
        );
    }
    let mut nearest = None;
    for line in lines {
        let line: Value = serde_json::from_str(line).context("a keyframe line is not JSON")?;
        let tick = line["tick"].as_u64().unwrap_or(u64::MAX) as usize;
        if tick > from {
            break;
        }
        nearest = Some(line);
    }
    let Some(line) = nearest else {
        return Ok(None);
    };
    let keyframe = Keyframe::parse(&line)?;
    if readings.times.get(keyframe.tick) != Some(&keyframe.time) {
        bail!(
            "the keyframe at tick {} is at time {}, but the readings have another time there",
            keyframe.tick,
            keyframe.time
        );
    }
    Ok(Some(keyframe))
}

/// Where recording lines go: written out, or compared with an expected
/// recording as they come.
enum Sink {
    Write(BufWriter<std::io::StdoutLock<'static>>),
    Compare {
        want: Vec<Value>,
        tolerance: f64,
        lines: usize,
        mismatches: usize,
    },
}

impl Sink {
    fn line(&mut self, got: &Value) -> Result<()> {
        match self {
            Sink::Write(out) => Ok(writeln!(out, "{got}")?),
            Sink::Compare {
                want,
                tolerance,
                lines,
                mismatches,
            } => {
                let index = *lines;
                *lines += 1;
                let Some(want) = want.get(index) else {
                    bail!("the expected recording ends before line {}", index + 1);
                };
                // A pinned graph's digest changes with every build of its
                // components, so the header is compared without it.
                let (want, got, tolerance) = if index == 0 {
                    (without_graph(want), without_graph(got), 0.0)
                } else {
                    (want.clone(), got.clone(), *tolerance)
                };
                if let Some(difference) = differs_at("line", &want, &got, tolerance) {
                    *mismatches += 1;
                    if *mismatches <= 5 {
                        let at = match index {
                            0 => "the header".to_string(),
                            n => format!("tick {}", n - 1),
                        };
                        eprintln!("{at}: {difference}");
                        eprintln!("  expected {want}");
                        eprintln!("  got      {got}");
                    }
                }
                Ok(())
            }
        }
    }

    /// Flush, or say whether everything matched.
    fn finish(self) -> Result<bool> {
        match self {
            Sink::Write(mut out) => {
                out.flush()?;
                Ok(false)
            }
            Sink::Compare {
                want,
                lines,
                mismatches,
                ..
            } => {
                if want.len() != lines {
                    bail!(
                        "expected {} lines after the header, recorded {}",
                        want.len().saturating_sub(1),
                        lines.saturating_sub(1)
                    );
                }
                if mismatches > 0 {
                    bail!("{mismatches} lines differ from the expected recording");
                }
                Ok(true)
            }
        }
    }
}

fn without_graph(line: &Value) -> Value {
    let mut line = line.clone();
    if let Value::Object(map) = &mut line {
        map.remove("graph");
    }
    line
}

/// Replay the readings through the graph and write the recording line by
/// line, or compare it with an expected one.
pub fn record(loaded: &Loaded, readings_path: &Path, options: &Options) -> Result<()> {
    let readings = read_readings(&loaded.layout, readings_path)?;
    if options.bits && options.expect.is_some() {
        bail!("--expect compares numbers, so it cannot be used with --format bits");
    }
    let mut sink = match &options.expect {
        Some(path) => Sink::Compare {
            want: read_expected(path)?,
            tolerance: options.tolerance,
            lines: 0,
            mismatches: 0,
        },
        None => Sink::Write(BufWriter::new(std::io::stdout().lock())),
    };
    let last = readings.times.len() - 1;
    let (from, to) = (options.from, options.to.unwrap_or(last));
    if from > to || to > last {
        bail!("ticks {from} to {to} are not within the readings' 0 to {last}");
    }
    let mut keyframes_out = None;
    let start = match (&options.keyframes, options.every) {
        (Some(path), Some(every)) => {
            if every == 0 || from != 0 {
                bail!("--every needs a number above 0, and records keyframes from the first tick");
            }
            let mut out = BufWriter::new(
                std::fs::File::create(path)
                    .with_context(|| format!("cannot write {}", path.display()))?,
            );
            let head = json!({
                "format": KEYFRAMES_FORMAT,
                "graph": loaded.graph.digest,
                "host": HOST_VERSION,
                "every": every,
            });
            writeln!(out, "{head}")?;
            keyframes_out = Some((out, every));
            None
        }
        (Some(path), None) => nearest_keyframe(path, loaded, &readings, from)?,
        (None, Some(_)) => bail!("--every needs --keyframes FILE to write them to"),
        (None, None) => None,
    };
    let (mut run, first) = match &start {
        Some(keyframe) => {
            eprintln!("starting from the keyframe before tick {}", keyframe.tick);
            (Run::restore(loaded, options.fuel, keyframe)?, keyframe.tick)
        }
        None => (Run::start(loaded, options.fuel)?, 0),
    };
    sink.line(&header(loaded, &readings, from, to))?;
    let started = Instant::now();
    let mut stopped = None;
    let mut ticks = 0;
    for index in first..=to {
        if let Some((out, every)) = &mut keyframes_out
            && index > 0
            && index % *every == 0
        {
            writeln!(
                out,
                "{}",
                run.keyframe(index, readings.times[index])?.json()
            )?;
        }
        ticks += 1;
        match run.step(&readings, index, options.bits) {
            Ok(_) if index < from => {}
            Ok(line) => sink.line(&line)?,
            Err(stop) => {
                sink.line(&stop.json())?;
                stopped = Some(stop);
                break;
            }
        }
    }
    if let Some((mut out, _)) = keyframes_out {
        out.flush()?;
    }
    let elapsed = started.elapsed();
    let fuel: Vec<String> = loaded
        .layout
        .nodes
        .iter()
        .zip(&run.most_fuel)
        .map(|(node, fuel)| format!("{} {fuel}", node.id))
        .collect();
    eprintln!(
        "{ticks} ticks in {:.1} ms ({:.2} µs a tick); most fuel a call: {}",
        elapsed.as_secs_f64() * 1e3,
        elapsed.as_secs_f64() * 1e6 / ticks.max(1) as f64,
        fuel.join(", ")
    );
    let failed = |stop: &Stopped| {
        let feature = if loaded
            .layout
            .nodes
            .iter()
            .any(|n| n.id == stop.node && n.instances > 1)
        {
            format!(", on feature {}", stop.instance)
        } else {
            String::new()
        };
        format_err!(
            "{} stopped at tick {} (time {}){feature}: {}",
            stop.node,
            stop.tick,
            stop.time,
            stop.reason
        )
    };
    let compared = sink.finish()?;
    match (stopped, compared) {
        (Some(stop), false) => Err(failed(&stop)),
        (Some(stop), true) => {
            eprintln!(
                "the recording matches the expected one, which stops too: {}",
                failed(&stop)
            );
            Ok(())
        }
        (None, false) => Ok(()),
        (None, true) => {
            eprintln!("all {ticks} ticks match the expected recording");
            Ok(())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::aberration::component::types::Event;

    fn port(port_type: PortType, shape: Shape) -> Port {
        Port {
            name: "p".into(),
            description: String::new(),
            port_type,
            shape,
        }
    }

    fn number(x: f64) -> Option<PortValue> {
        Some(PortValue::Number(x))
    }

    #[test]
    fn per_feature_ports_see_their_lane_and_one_lane_broadcasts() {
        let x = port(PortType::Features, Shape::PerFeature);
        let lanes = Flow::Lanes(vec![number(1.0), None, number(3.0)]);
        assert!(matches!(feed(&x, &lanes, 2), Some(PortValue::Number(3.0))));
        assert!(feed(&x, &lanes, 1).is_none());
        let one = Flow::Lanes(vec![number(7.0)]);
        assert!(matches!(feed(&x, &one, 2), Some(PortValue::Number(7.0))));
    }

    #[test]
    fn a_joint_port_sees_the_vector_only_when_every_feature_has_a_value() {
        let x = port(PortType::Features, Shape::Joint);
        let full = Flow::Lanes(vec![number(1.0), number(2.0)]);
        assert!(matches!(feed(&x, &full, 0), Some(PortValue::Vector(v)) if v == [1.0, 2.0]));
        let gap = Flow::Lanes(vec![number(1.0), None]);
        assert!(feed(&x, &gap, 0).is_none());
        let score = port(PortType::Score, Shape::Joint);
        assert!(matches!(
            feed(&score, &Flow::Lanes(vec![number(0.5)]), 0),
            Some(PortValue::Number(0.5))
        ));
    }

    #[test]
    fn the_host_checks_what_a_component_gives() {
        let features = port(PortType::Features, Shape::PerFeature);
        assert!(carries(&features, &PortValue::Number(1.0)).is_ok());
        assert_eq!(
            carries(&features, &PortValue::Number(f64::NAN)).unwrap_err(),
            "it gave NaN as a number on p; every number must be finite"
        );
        assert_eq!(
            carries(&features, &PortValue::Vector(vec![1.0])).unwrap_err(),
            "it gave a vector on p, which carries features"
        );
        let joint = port(PortType::Features, Shape::Joint);
        assert!(carries(&joint, &PortValue::Vector(vec![1.0, 2.0])).is_ok());
        assert_eq!(
            carries(&joint, &PortValue::Number(1.0)).unwrap_err(),
            "it gave a number on p, which carries features as a vector"
        );
        let p_value = port(PortType::PValue, Shape::PerFeature);
        assert_eq!(
            carries(&p_value, &PortValue::Number(1.5)).unwrap_err(),
            "it gave 1.5 on p, a p-value, which must lie in 0 to 1"
        );
        let event = port(PortType::Event, Shape::PerFeature);
        let fired = PortValue::Event(Event {
            reason: "r".into(),
            strength: f64::INFINITY,
        });
        assert_eq!(
            carries(&event, &fired).unwrap_err(),
            "it gave inf as a strength on p; every number must be finite"
        );
        assert!(carries(&event, &PortValue::Number(1.0)).is_err());
    }

    fn layout(text: &str) -> Layout {
        let graph = Graph::parse(text).unwrap();
        let card = crate::engine::Card {
            title: String::new(),
            description: String::new(),
            role: crate::engine::Role::Transform,
            category: "c".into(),
            version: "0.1.0".into(),
            inputs: vec![port(PortType::Features, Shape::PerFeature)],
            outputs: vec![],
            settings: vec![],
            learns: false,
        };
        graph::lay_out(&graph, &[card]).unwrap()
    }

    fn readings(csv: &str) -> Result<Readings> {
        let dir = std::env::temp_dir().join(format!("aberration-host-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let n = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let file = dir.join(format!("{n}.csv"));
        std::fs::write(&file, csv).unwrap();
        let layout = layout(
            r#"{"format": "aberration.graph/1", "title": "t",
                "inputs": [{"id": "t", "readings": [{"source": "s", "entity": "e", "field": "a"},
                                                    {"source": "s", "entity": "e", "field": "b"}]}],
                "nodes": [{"id": "n", "component": "c@0.1.0"}],
                "wires": [{"from": "t", "to": "n.p"}]}"#,
        );
        read_readings(&layout, &file)
    }

    #[test]
    fn readings_come_by_column_name_with_gaps_as_no_value() {
        let got = readings("time,other,t[1],t[0]\n1,x,2.5,\n2,y,NaN,inf\n").unwrap();
        assert_eq!(got.times, [1, 2]);
        assert!(matches!(
            got.inputs[0][0][..],
            [None, Some(PortValue::Number(2.5))]
        ));
        assert!(matches!(got.inputs[0][1][..], [None, None]));
    }

    #[test]
    fn bad_readings_are_refused_in_plain_words() {
        let error = |csv: &str| format!("{:#}", readings(csv).err().unwrap());
        assert_eq!(
            error("time,t[0]\n1,2\n"),
            "the CSV has no column \"t[1]\" for input \"t\""
        );
        assert_eq!(
            error("time,t[0],t[1]\n2,1,1\n2,1,1\n"),
            "row 3: time 2 does not come after 2"
        );
        assert_eq!(
            error("time,t[0],t[1]\n1,1\n"),
            "row 2 has 2 cells; the header has 3"
        );
        assert_eq!(
            error("time,t[0],t[1]\n1,a,1\n"),
            "row 2: \"a\" is not a number: invalid float literal"
        );
        assert_eq!(error("time,t[0],t[1]\n"), "the CSV has no rows");
    }

    #[test]
    fn component_names_stay_in_the_library() {
        assert_eq!(
            named("rolling-mean@0.1.0").unwrap(),
            ("rolling-mean", "0.1.0")
        );
        assert!(named("../x@1").is_err());
        assert!(named("/tmp/x@1").is_err());
        assert!(named("x").is_err());
    }

    #[test]
    fn cards_with_clashing_port_names_are_refused() {
        let mut card = crate::engine::Card {
            title: String::new(),
            description: String::new(),
            role: crate::engine::Role::Transform,
            category: "c".into(),
            version: "0.1.0".into(),
            inputs: vec![],
            outputs: vec![
                port(PortType::Score, Shape::PerFeature),
                port(PortType::Score, Shape::PerFeature),
            ],
            settings: vec![],
            learns: false,
        };
        assert_eq!(
            check_card(&card).unwrap_err(),
            "its card has two output ports called \"p\""
        );
        card.outputs[1].name = "a.b".into();
        assert!(check_card(&card).is_err());
        card.outputs[1].name = "q".into();
        assert!(check_card(&card).is_ok());
    }

    #[test]
    fn a_keyframe_reads_back_as_written() {
        let mut nodes = std::collections::BTreeMap::new();
        nodes.insert("smooth".to_string(), vec![vec![1u8, 2, 255], vec![]]);
        let keyframe = Keyframe {
            tick: 250,
            time: 7,
            nodes,
        };
        let line = keyframe.json();
        assert_eq!(
            line.to_string(),
            r#"{"nodes":{"smooth":["AQL/",""]},"tick":250,"time":7}"#
        );
        let back = Keyframe::parse(&line).unwrap();
        assert_eq!((back.tick, back.time), (250, 7));
        assert_eq!(back.nodes, keyframe.nodes);
        assert!(Keyframe::parse(&json!({"tick": 1})).is_err());
    }
}
