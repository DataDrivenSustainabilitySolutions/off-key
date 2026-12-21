//! Run a graph of components on recorded readings and record every port at
//! every tick, as `aberration.recording/1`.

use crate::builtin_remote::{
    self, AttributionRecord, CallOutcome, DisabledHostCaller, ForecastRecord, HostCaller,
    MAX_FORECAST_BATCH, RemoteInstance, StdioHostCaller,
};
use crate::engine::{self, Card, Host, Port, PortType, PortValue, Running, Setting, Shape, Tick};
use crate::graph::{self, Graph, Kind, Layout, Width};
use crate::replay::{differs_at, read_expected, settings, value_json};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::io::{BufReader, BufWriter, Write};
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
    /// Enable interactive stdio JSON-RPC calls to the parent process for remote model nodes.
    pub host_calls: bool,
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
            host_calls: false,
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

impl Loaded {
    pub fn has_remote(&self) -> bool {
        self.hosts.iter().any(Host::is_remote)
    }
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
            if let Some(remote) = builtin_remote::lookup(name) {
                if remote.card().version != version {
                    return Err(format!(
                        "{name} is version {}, not {version}",
                        remote.card().version
                    ));
                }
                return Ok(remote.digest().to_string());
            }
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
    let mut by_remote: HashMap<String, (usize, String)> = HashMap::new();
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
            if let Some(remote) = builtin_remote::lookup(name) {
                if !by_remote.contains_key(name) {
                    let actual = remote.digest().to_string();
                    check_card(remote.card())?;
                    hosts.push(Host::remote(remote));
                    by_remote.insert(name.to_string(), (hosts.len() - 1, actual));
                }
                let (index, actual) = &by_remote[name];
                if actual != digest {
                    return Err(format!(
                        "host built-in {name} is {actual}, but the graph pins {digest}"
                    ));
                }
                let index = *index;
                if hosts[index].card().version != version {
                    return Err(format!(
                        "{name} is version {}, not {version}",
                        hosts[index].card().version
                    ));
                }
                return Ok(index);
            }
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
    pub(crate) times: Vec<i64>,
    /// `inputs[i][t]`: graph input `i` at tick `t`.
    pub(crate) inputs: Vec<Vec<Vec<Option<PortValue>>>>,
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
#[derive(Debug)]
pub struct Stopped {
    pub node: String,
    pub instance: usize,
    pub tick: usize,
    pub time: i64,
    pub reason: String,
}

impl Stopped {
    pub(crate) fn json(&self) -> Value {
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
    fn new(loaded: &'a Loaded, instances: Vec<Vec<Running>>) -> Run<'a> {
        Run {
            loaded,
            instances,
            values: loaded
                .layout
                .slots
                .iter()
                .map(|(_, kind)| Flow::empty(kind))
                .collect(),
            most_fuel: vec![0; loaded.layout.nodes.len()],
        }
    }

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
        Ok(Run::new(loaded, instances))
    }

    /// Rebuild every instance from a keyframe's snapshots.
    pub(crate) fn restore(loaded: &'a Loaded, fuel: u64, keyframe: &Keyframe) -> Result<Run<'a>> {
        let mut instances = Vec::new();
        for node in &loaded.layout.nodes {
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
            let restored = snapshots
                .iter()
                .map(|snapshot| host.restore(settings, snapshot, fuel))
                .collect::<Result<Vec<_>>>()
                .with_context(|| {
                    format!("{} cannot restore from tick {}", node.id, keyframe.tick)
                })?;
            instances.push(restored);
        }
        Ok(Run::new(loaded, instances))
    }

    /// Every instance's state before tick `tick`, as a keyframe. Each live
    /// instance is then replaced by one restored from its snapshot, so a
    /// replay that starts from this keyframe continues from exactly the
    /// state this one does, fuel and memory included.
    pub(crate) fn keyframe(
        &mut self,
        tick: usize,
        time: i64,
        readings: String,
        fuel: u64,
    ) -> Result<Keyframe, Stopped> {
        let mut nodes = std::collections::BTreeMap::new();
        for (node, instances) in self.loaded.layout.nodes.iter().zip(&mut self.instances) {
            let host = &self.loaded.hosts[self.loaded.uses[node.index]];
            let settings = &self.loaded.settings[node.index];
            let mut snapshots = Vec::with_capacity(instances.len());
            for (instance, running) in instances.iter_mut().enumerate() {
                let stopped = |what: &str, error: wasmtime::Error| Stopped {
                    node: node.id.clone(),
                    instance,
                    tick,
                    time,
                    reason: format!("{what}: {error:#}"),
                };
                let snapshot = running
                    .snapshot()
                    .map_err(|error| stopped("taking its snapshot failed", error))?;
                *running = host
                    .restore(settings, &snapshot, fuel)
                    .map_err(|error| stopped("its own snapshot does not restore", error))?;
                snapshots.push(snapshot);
            }
            nodes.insert(node.id.clone(), snapshots);
        }
        Ok(Keyframe {
            tick,
            time,
            readings,
            nodes,
        })
    }

    /// Run every node on tick `index` of the readings and give the recording
    /// line, or where it stopped.
    pub fn step(
        &mut self,
        readings: &Readings,
        index: usize,
        bits: bool,
    ) -> Result<Value, Stopped> {
        self.step_with_caller(readings, index, bits, &mut DisabledHostCaller)
    }

    /// Run every node on tick `index` using `caller` for any host-backed remote model nodes.
    pub fn step_with_caller(
        &mut self,
        readings: &Readings,
        index: usize,
        bits: bool,
        caller: &mut dyn HostCaller,
    ) -> Result<Value, Stopped> {
        let layout = &self.loaded.layout;
        let time = readings.times[index];
        for (slot, kind) in layout.slots.iter().enumerate() {
            self.values[slot] = Flow::empty(&kind.1);
        }
        for (i, input) in readings.inputs.iter().enumerate() {
            self.values[i] = Flow::Lanes(input[index].clone());
        }
        let mut forecasts: Vec<ForecastRecord> = Vec::new();
        let mut attributions: Vec<AttributionRecord> = Vec::new();
        for (position, node) in layout.nodes.iter().enumerate() {
            let host = &self.loaded.hosts[self.loaded.uses[node.index]];
            let card = host.card();
            if host.is_remote() {
                let is_window_scorer = matches!(
                    self.instances[position]
                        .first_mut()
                        .and_then(Running::as_remote_mut),
                    Some(RemoteInstance::WindowScore(_))
                );
                if is_window_scorer {
                    let row = vector_of(&self.values[node.inputs[0]]);
                    let scorer = self.instances[position][0]
                        .as_remote_mut()
                        .and_then(RemoteInstance::as_window_scorer_mut)
                        .expect("window scorer instance");
                    if scorer.push_observation(row) {
                        let model = scorer.config().model.clone();
                        let window = scorer.window();
                        match caller.score_window(&model, &[window]) {
                            CallOutcome::Ok(reply) => {
                                if reply.scores.len() != 1 {
                                    return Err(Stopped {
                                        node: node.id.clone(),
                                        instance: 0,
                                        tick: index,
                                        time,
                                        reason: format!(
                                            "inference host returned {} scores for 1 requested",
                                            reply.scores.len(),
                                        ),
                                    });
                                }
                                let feat_scores = reply
                                    .feature_scores
                                    .and_then(|mut all| all.drain(..).next());
                                if let Err(error) = scorer.apply_score(reply.scores[0], feat_scores)
                                {
                                    return Err(Stopped {
                                        node: node.id.clone(),
                                        instance: 0,
                                        tick: index,
                                        time,
                                        reason: format!("{error:#}"),
                                    });
                                }
                            }
                            CallOutcome::Retryable => {}
                            CallOutcome::Fatal(reason) => {
                                return Err(Stopped {
                                    node: node.id.clone(),
                                    instance: 0,
                                    tick: index,
                                    time,
                                    reason,
                                });
                            }
                        }
                    }
                    if let Some(attr) = scorer.current_attribution(&node.id) {
                        attributions.push(attr);
                    }
                    let outputs = scorer.current_outputs();
                    store_outputs(card, &mut self.values, node.outputs, 0, outputs).map_err(
                        |reason| Stopped {
                            node: node.id.clone(),
                            instance: 0,
                            tick: index,
                            time,
                            reason,
                        },
                    )?;
                    continue;
                }
                let mut need_lanes: Vec<usize> = Vec::new();
                let mut windows: Vec<Vec<Option<f64>>> = Vec::new();
                let mut model_horizon: Option<(String, usize)> = None;
                for (instance, running) in self.instances[position].iter_mut().enumerate() {
                    let remote = running
                        .as_remote_mut()
                        .and_then(RemoteInstance::as_forecast_mut)
                        .expect("remote forecast host always creates forecast instances");
                    if remote.needs_forecast() {
                        need_lanes.push(instance);
                        windows.push(remote.window());
                        model_horizon.get_or_insert_with(|| {
                            (remote.config().model.clone(), remote.config().horizon)
                        });
                    }
                }
                if let Some((model, horizon)) = model_horizon {
                    for (chunk_lanes, chunk_windows) in need_lanes
                        .chunks(MAX_FORECAST_BATCH)
                        .zip(windows.chunks(MAX_FORECAST_BATCH))
                    {
                        match caller.forecast(&model, horizon, chunk_windows) {
                            CallOutcome::Ok(reply) => {
                                if reply.quantiles.len() != chunk_lanes.len() {
                                    return Err(Stopped {
                                        node: node.id.clone(),
                                        instance: chunk_lanes[0],
                                        tick: index,
                                        time,
                                        reason: format!(
                                            "forecast host returned {} series for {} requested",
                                            reply.quantiles.len(),
                                            chunk_lanes.len()
                                        ),
                                    });
                                }
                                for (&lane, step_qs) in
                                    chunk_lanes.iter().zip(reply.quantiles.iter())
                                {
                                    let remote = self.instances[position][lane]
                                        .as_remote_mut()
                                        .and_then(RemoteInstance::as_forecast_mut)
                                        .expect("remote forecast instance");
                                    if let Err(error) =
                                        remote.apply_forecast(&reply.levels, step_qs)
                                    {
                                        return Err(Stopped {
                                            node: node.id.clone(),
                                            instance: lane,
                                            tick: index,
                                            time,
                                            reason: format!("{error:#}"),
                                        });
                                    }
                                }
                            }
                            CallOutcome::Retryable => {}
                            CallOutcome::Fatal(reason) => {
                                return Err(Stopped {
                                    node: node.id.clone(),
                                    instance: chunk_lanes[0],
                                    tick: index,
                                    time,
                                    reason,
                                });
                            }
                        }
                    }
                }
                for (instance, running) in self.instances[position].iter_mut().enumerate() {
                    let stopped = |reason: String| Stopped {
                        node: node.id.clone(),
                        instance,
                        tick: index,
                        time,
                        reason,
                    };
                    let observed = feed(&card.inputs[0], &self.values[node.inputs[0]], instance)
                        .and_then(number_of);
                    let remote = running
                        .as_remote_mut()
                        .and_then(RemoteInstance::as_forecast_mut)
                        .expect("remote forecast instance");
                    let (outputs, evidence) = remote.advance(observed);
                    if let Some(fc) = evidence {
                        forecasts.push(ForecastRecord {
                            node: node.id.clone(),
                            lane: instance,
                            lead: fc.lead,
                            expected: fc.expected,
                            lower: fc.lower,
                            upper: fc.upper,
                            future: remote.future_steps(),
                        });
                    }
                    store_outputs(card, &mut self.values, node.outputs, instance, outputs)
                        .map_err(stopped)?;
                }
                continue;
            }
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
                store_outputs(card, &mut self.values, node.outputs, instance, outputs)
                    .map_err(stopped)?;
            }
        }
        Ok(tick_line(
            layout,
            &self.values,
            time,
            bits,
            &forecasts,
            &attributions,
        ))
    }

    /// Run a contiguous segment `[start..=end]` in topological node order so
    /// remote model nodes batch up to `MAX_FORECAST_BATCH` windows per host call,
    /// producing identical results to stepping tick by tick.
    pub fn step_segment(
        &mut self,
        readings: &Readings,
        start: usize,
        end: usize,
        bits: bool,
        caller: &mut dyn HostCaller,
    ) -> (Vec<Value>, Option<Stopped>) {
        let layout = &self.loaded.layout;
        let seg_len = end - start + 1;
        let mut slot_flows: Vec<Vec<Flow>> = layout
            .slots
            .iter()
            .map(|(_, kind)| vec![Flow::empty(kind); seg_len])
            .collect();
        for (i, input) in readings.inputs.iter().enumerate() {
            for offset in 0..seg_len {
                slot_flows[i][offset] = Flow::Lanes(input[start + offset].clone());
            }
        }
        let mut tick_forecasts: Vec<Vec<ForecastRecord>> = vec![Vec::new(); seg_len];
        let mut tick_attributions: Vec<Vec<AttributionRecord>> = vec![Vec::new(); seg_len];
        let mut valid_len = seg_len;
        let mut earliest_stop: Option<Stopped> = None;

        for (position, node) in layout.nodes.iter().enumerate() {
            let host = &self.loaded.hosts[self.loaded.uses[node.index]];
            let card = host.card();
            if host.is_remote() {
                let is_window_scorer = matches!(
                    self.instances[position]
                        .first_mut()
                        .and_then(Running::as_remote_mut),
                    Some(RemoteInstance::WindowScore(_))
                );
                if is_window_scorer {
                    let rows: Vec<Option<Vec<Option<f64>>>> = (0..valid_len)
                        .map(|offset| vector_of(&slot_flows[node.inputs[0]][offset]))
                        .collect();
                    let scorer = self.instances[position][0]
                        .as_remote_mut()
                        .and_then(RemoteInstance::as_window_scorer_mut)
                        .expect("window scorer instance");
                    let model = scorer.config().model.clone();
                    // Pass 1: dry-schedule every trigger window in this segment.
                    let mut planner = scorer.clone();
                    let mut triggers: Vec<(usize, Vec<Vec<Option<f64>>>)> = Vec::new();
                    for (offset, row) in rows.iter().enumerate() {
                        if let Some(window) = planner.plan_tick(row.clone()) {
                            triggers.push((offset, window));
                        }
                    }
                    // Pass 2: score windows in batches of MAX_FORECAST_BATCH.
                    let mut fetched: HashMap<usize, (f64, Option<Vec<f64>>)> = HashMap::new();
                    for chunk in triggers.chunks(MAX_FORECAST_BATCH) {
                        let batch: Vec<Vec<Vec<Option<f64>>>> =
                            chunk.iter().map(|(_, w)| w.clone()).collect();
                        match caller.score_window(&model, &batch) {
                            CallOutcome::Ok(reply) => {
                                if reply.scores.len() != chunk.len() {
                                    let (offset, _) = chunk[0];
                                    valid_len = valid_len.min(offset);
                                    earliest_stop = Some(Stopped {
                                        node: node.id.clone(),
                                        instance: 0,
                                        tick: start + offset,
                                        time: readings.times[start + offset],
                                        reason: format!(
                                            "inference host returned {} scores for {} requested",
                                            reply.scores.len(),
                                            chunk.len()
                                        ),
                                    });
                                    break;
                                }
                                let mut feats_iter =
                                    reply.feature_scores.unwrap_or_default().into_iter();
                                for ((offset, _), score) in chunk.iter().zip(reply.scores) {
                                    fetched.insert(*offset, (score, feats_iter.next()));
                                }
                            }
                            CallOutcome::Retryable => {}
                            CallOutcome::Fatal(reason) => {
                                let (offset, _) = chunk[0];
                                valid_len = valid_len.min(offset);
                                earliest_stop = Some(Stopped {
                                    node: node.id.clone(),
                                    instance: 0,
                                    tick: start + offset,
                                    time: readings.times[start + offset],
                                    reason,
                                });
                                break;
                            }
                        }
                    }
                    // Pass 3: advance real instance causally with fetched scores.
                    let remote_limit = valid_len;
                    for (offset, row) in rows.into_iter().enumerate().take(remote_limit) {
                        let index = start + offset;
                        let time = readings.times[index];
                        let _ = scorer.push_observation(row);
                        if let Some((score, feat_scores)) = fetched.remove(&offset)
                            && let Err(error) = scorer.apply_score(score, feat_scores)
                        {
                            valid_len = offset;
                            earliest_stop = Some(Stopped {
                                node: node.id.clone(),
                                instance: 0,
                                tick: index,
                                time,
                                reason: format!("{error:#}"),
                            });
                            break;
                        }
                        if let Some(attr) = scorer.current_attribution(&node.id) {
                            tick_attributions[offset].push(attr);
                        }
                        if let Err(reason) = store_outputs_at(
                            card,
                            &mut slot_flows,
                            node.outputs,
                            offset,
                            0,
                            scorer.current_outputs(),
                        ) {
                            valid_len = offset;
                            earliest_stop = Some(Stopped {
                                node: node.id.clone(),
                                instance: 0,
                                tick: index,
                                time,
                                reason,
                            });
                            break;
                        }
                    }
                    continue;
                }
                let n_lanes = self.instances[position].len();
                let mut observed_all: Vec<Vec<Option<f64>>> = vec![vec![None; valid_len]; n_lanes];
                for offset in 0..valid_len {
                    for (instance, lane_obs) in observed_all.iter_mut().enumerate() {
                        lane_obs[offset] = feed(
                            &card.inputs[0],
                            &slot_flows[node.inputs[0]][offset],
                            instance,
                        )
                        .and_then(number_of);
                    }
                }
                // Pass 1: dry-schedule every trigger window across all lanes in this segment.
                let mut triggers: Vec<(usize, usize, Vec<Option<f64>>)> = Vec::new();
                let mut model_horizon: Option<(String, usize)> = None;
                for (instance, running) in self.instances[position].iter_mut().enumerate() {
                    let remote = running
                        .as_remote_mut()
                        .and_then(RemoteInstance::as_forecast_mut)
                        .expect("remote forecast instance");
                    model_horizon.get_or_insert_with(|| {
                        (remote.config().model.clone(), remote.config().horizon)
                    });
                    let mut planner = remote.clone();
                    for (offset, &obs) in observed_all[instance].iter().enumerate() {
                        if let Some(window) = planner.plan_tick(obs) {
                            triggers.push((offset, instance, window));
                        }
                    }
                }
                // Sort triggers chronologically so fatal stops pinpoint the earliest tick.
                triggers.sort_by_key(|&(offset, instance, _)| (offset, instance));

                // Pass 2: fetch forecasts in batches of MAX_FORECAST_BATCH.
                type ForecastWindow = (Vec<f64>, Vec<Vec<f64>>);
                let mut fetched: HashMap<(usize, usize), ForecastWindow> = HashMap::new();
                if let Some((model, horizon)) = model_horizon {
                    for chunk in triggers.chunks(MAX_FORECAST_BATCH) {
                        let batch: Vec<Vec<Option<f64>>> =
                            chunk.iter().map(|(_, _, w)| w.clone()).collect();
                        match caller.forecast(&model, horizon, &batch) {
                            CallOutcome::Ok(reply) => {
                                if reply.quantiles.len() != chunk.len() {
                                    let (offset, instance, _) = chunk[0];
                                    valid_len = valid_len.min(offset);
                                    earliest_stop = Some(Stopped {
                                        node: node.id.clone(),
                                        instance,
                                        tick: start + offset,
                                        time: readings.times[start + offset],
                                        reason: format!(
                                            "forecast host returned {} series for {} requested",
                                            reply.quantiles.len(),
                                            chunk.len()
                                        ),
                                    });
                                    break;
                                }
                                for ((offset, instance, _), qs) in chunk.iter().zip(reply.quantiles)
                                {
                                    fetched
                                        .insert((*instance, *offset), (reply.levels.clone(), qs));
                                }
                            }
                            CallOutcome::Retryable => {}
                            CallOutcome::Fatal(reason) => {
                                let (offset, instance, _) = chunk[0];
                                valid_len = valid_len.min(offset);
                                earliest_stop = Some(Stopped {
                                    node: node.id.clone(),
                                    instance,
                                    tick: start + offset,
                                    time: readings.times[start + offset],
                                    reason,
                                });
                                break;
                            }
                        }
                    }
                }

                // Pass 3: advance real instances causally with fetched forecasts.
                let remote_limit = valid_len;
                'remote_ticks: for offset in 0..remote_limit {
                    let index = start + offset;
                    let time = readings.times[index];
                    for (instance, running) in self.instances[position].iter_mut().enumerate() {
                        let remote = running
                            .as_remote_mut()
                            .and_then(RemoteInstance::as_forecast_mut)
                            .expect("remote forecast instance");
                        if let Some((levels, qs)) = fetched.remove(&(instance, offset))
                            && let Err(error) = remote.apply_forecast(&levels, &qs)
                        {
                            valid_len = offset;
                            earliest_stop = Some(Stopped {
                                node: node.id.clone(),
                                instance,
                                tick: index,
                                time,
                                reason: format!("{error:#}"),
                            });
                            break 'remote_ticks;
                        }
                        let (outputs, evidence) = remote.advance(observed_all[instance][offset]);
                        if let Some(fc) = evidence {
                            tick_forecasts[offset].push(ForecastRecord {
                                node: node.id.clone(),
                                lane: instance,
                                lead: fc.lead,
                                expected: fc.expected,
                                lower: fc.lower,
                                upper: fc.upper,
                                future: remote.future_steps(),
                            });
                        }
                        if let Err(reason) = store_outputs_at(
                            card,
                            &mut slot_flows,
                            node.outputs,
                            offset,
                            instance,
                            outputs,
                        ) {
                            valid_len = offset;
                            earliest_stop = Some(Stopped {
                                node: node.id.clone(),
                                instance,
                                tick: index,
                                time,
                                reason,
                            });
                            break 'remote_ticks;
                        }
                    }
                }
                continue;
            }

            let wasm_limit = valid_len;
            'wasm_ticks: for offset in 0..wasm_limit {
                let index = start + offset;
                let time = readings.times[index];
                for (instance, running) in self.instances[position].iter_mut().enumerate() {
                    let tick = Tick {
                        time,
                        inputs: card
                            .inputs
                            .iter()
                            .zip(&node.inputs)
                            .map(|(port, &slot)| feed(port, &slot_flows[slot][offset], instance))
                            .collect(),
                    };
                    let outputs = running.step(&tick);
                    self.most_fuel[position] = self.most_fuel[position].max(running.used());
                    let outputs = match outputs {
                        Ok(values) => values,
                        Err(error) => {
                            valid_len = offset;
                            earliest_stop = Some(Stopped {
                                node: node.id.clone(),
                                instance,
                                tick: index,
                                time,
                                reason: format!("{error:#}"),
                            });
                            break 'wasm_ticks;
                        }
                    };
                    if let Err(reason) = store_outputs_at(
                        card,
                        &mut slot_flows,
                        node.outputs,
                        offset,
                        instance,
                        outputs,
                    ) {
                        valid_len = offset;
                        earliest_stop = Some(Stopped {
                            node: node.id.clone(),
                            instance,
                            tick: index,
                            time,
                            reason,
                        });
                        break 'wasm_ticks;
                    }
                }
            }
        }

        let mut lines = Vec::with_capacity(valid_len);
        for offset in 0..valid_len {
            let time = readings.times[start + offset];
            let mut ports = Map::new();
            for (slot_idx, (key, _)) in layout.slots.iter().enumerate() {
                ports.insert(key.clone(), slot_flows[slot_idx][offset].json(bits));
            }
            let mut line = Map::new();
            line.insert("time".into(), json!(time));
            line.insert("ports".into(), Value::Object(ports));
            if !tick_forecasts[offset].is_empty() {
                line.insert("forecasts".into(), json!(tick_forecasts[offset]));
            }
            if !tick_attributions[offset].is_empty() {
                line.insert("attributions".into(), json!(tick_attributions[offset]));
            }
            lines.push(Value::Object(line));
        }
        (lines, earliest_stop)
    }
}

fn number_of(value: PortValue) -> Option<f64> {
    match value {
        PortValue::Number(x) if x.is_finite() => Some(x),
        _ => None,
    }
}

fn vector_of(flow: &Flow) -> Option<Vec<Option<f64>>> {
    match flow {
        Flow::Lanes(lanes) => Some(
            lanes
                .iter()
                .map(|v| v.clone().and_then(number_of))
                .collect(),
        ),
        Flow::Vector(vector) => vector
            .as_ref()
            .map(|xs| xs.iter().map(|&x| x.is_finite().then_some(x)).collect()),
    }
}

fn store_outputs(
    card: &Card,
    values: &mut [Flow],
    base_slot: usize,
    instance: usize,
    outputs: Vec<Option<PortValue>>,
) -> Result<(), String> {
    for (k, (port, output)) in card.outputs.iter().zip(outputs).enumerate() {
        if let Some(value) = &output {
            carries(port, value)?;
        }
        match &mut values[base_slot + k] {
            Flow::Lanes(lanes) => lanes[instance] = output,
            Flow::Vector(vector) => {
                *vector = match output {
                    Some(PortValue::Vector(xs)) => Some(xs),
                    _ => None,
                }
            }
        }
    }
    Ok(())
}

fn store_outputs_at(
    card: &Card,
    slot_flows: &mut [Vec<Flow>],
    base_slot: usize,
    offset: usize,
    instance: usize,
    outputs: Vec<Option<PortValue>>,
) -> Result<(), String> {
    for (k, (port, output)) in card.outputs.iter().zip(outputs).enumerate() {
        if let Some(value) = &output {
            carries(port, value)?;
        }
        match &mut slot_flows[base_slot + k][offset] {
            Flow::Lanes(lanes) => lanes[instance] = output,
            Flow::Vector(vector) => {
                *vector = match output {
                    Some(PortValue::Vector(xs)) => Some(xs),
                    _ => None,
                }
            }
        }
    }
    Ok(())
}

fn tick_line(
    layout: &Layout,
    values: &[Flow],
    time: i64,
    bits: bool,
    forecasts: &[ForecastRecord],
    attributions: &[AttributionRecord],
) -> Value {
    let mut ports = Map::new();
    for ((key, _), flow) in layout.slots.iter().zip(values) {
        ports.insert(key.clone(), flow.json(bits));
    }
    let mut line = Map::new();
    line.insert("time".into(), json!(time));
    line.insert("ports".into(), Value::Object(ports));
    if !forecasts.is_empty() {
        line.insert("forecasts".into(), json!(forecasts));
    }
    if !attributions.is_empty() {
        line.insert("attributions".into(), json!(attributions));
    }
    Value::Object(line)
}

pub fn header(loaded: &Loaded, readings: &Readings, window: (usize, usize), every: usize) -> Value {
    let (from, to) = window;
    json!({
        "format": FORMAT,
        "graph": loaded.graph.digest,
        "host": HOST_VERSION,
        "every": every,
        "from": readings.times[from],
        "to": readings.times[to],
        "ticks": to - from + 1,
    })
}

/// How often a replay snapshots every node unless told otherwise.
pub const DEFAULT_EVERY: usize = 250;

pub const KEYFRAMES_FORMAT: &str = "aberration.keyframes/1";

/// Every instance's snapshot before one tick, so a replay can start there.
#[derive(Debug, PartialEq)]
pub struct Keyframe {
    pub tick: usize,
    pub time: i64,
    /// The digest of the readings of every tick before this one.
    pub readings: String,
    /// Snapshots by node id, one per instance.
    pub nodes: std::collections::BTreeMap<String, Vec<Vec<u8>>>,
}

impl Keyframe {
    pub(crate) fn json(&self) -> Value {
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
        json!({"tick": self.tick, "time": self.time, "readings": self.readings, "nodes": nodes})
    }

    pub(crate) fn parse(line: &str) -> Result<Keyframe> {
        use base64::Engine as _;
        #[derive(serde::Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Line {
            tick: usize,
            time: i64,
            readings: String,
            nodes: std::collections::BTreeMap<String, Vec<String>>,
        }
        let line: Line = serde_json::from_str(line).context("a keyframe line is not valid")?;
        let mut nodes = std::collections::BTreeMap::new();
        for (id, snapshots) in line.nodes {
            let decoded = snapshots
                .iter()
                .map(|text| {
                    base64::engine::general_purpose::STANDARD
                        .decode(text)
                        .map_err(|error| format_err!("a snapshot of {id} is not base64: {error}"))
                })
                .collect::<Result<Vec<_>>>()?;
            nodes.insert(id, decoded);
        }
        Ok(Keyframe {
            tick: line.tick,
            time: line.time,
            readings: line.readings,
            nodes,
        })
    }
}

/// Digests of the readings so far, one step per tick: a keyframe is only
/// valid for the same readings before it.
#[derive(Clone)]
struct ReadingsDigest(Sha256);

impl ReadingsDigest {
    fn new() -> ReadingsDigest {
        ReadingsDigest(Sha256::new())
    }

    fn add(&mut self, readings: &Readings, tick: usize) {
        self.0.update(readings.times[tick].to_le_bytes());
        for input in &readings.inputs {
            for lane in &input[tick] {
                match lane {
                    Some(PortValue::Number(x)) => {
                        self.0.update([1]);
                        self.0.update(x.to_bits().to_le_bytes());
                    }
                    _ => self.0.update([0]),
                }
            }
        }
    }

    fn digest(&self) -> String {
        let hex: String = self
            .0
            .clone()
            .finalize()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        format!("sha256:{hex}")
    }
}

/// The keyframes file's snapshot interval, after checking it is of this
/// graph and host, and the nearest keyframe at or before tick `from`.
fn nearest_keyframe(
    lines: impl Iterator<Item = std::io::Result<String>>,
    graph: &str,
    from: usize,
) -> Result<(usize, Option<Keyframe>)> {
    #[derive(serde::Deserialize)]
    struct Head {
        format: String,
        graph: String,
        host: String,
        every: usize,
    }
    #[derive(serde::Deserialize)]
    struct Tick {
        tick: usize,
    }
    let mut lines = lines.filter(|line| !matches!(line, Ok(line) if line.is_empty()));
    let head = lines.next().context("the keyframes file is empty")??;
    let head: Head = serde_json::from_str(&head).context("the keyframes header is not valid")?;
    if head.every == 0 {
        bail!("the keyframes header says every 0 ticks; the interval must be above 0");
    }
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
            head.host,
        );
    }
    let mut nearest: Option<(usize, String)> = None;
    for line in lines {
        let line = line?;
        let tick = serde_json::from_str::<Tick>(&line)
            .context("a keyframe line has no tick")?
            .tick;
        if tick % head.every != 0 || nearest.as_ref().is_some_and(|(last, _)| tick <= *last) {
            bail!(
                "the keyframe at tick {tick} is out of place for keyframes every {} ticks",
                head.every
            );
        }
        if tick > from {
            break;
        }
        nearest = Some((tick, line));
    }
    let keyframe = nearest
        .map(|(_, line)| Keyframe::parse(&line))
        .transpose()?;
    Ok((head.every, keyframe))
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
    let mut start = None;
    let mut every = options.every.unwrap_or(DEFAULT_EVERY);
    let mut keyframes_out = None;
    match (
        &options.keyframes,
        options.every.is_some() || options.from == 0,
    ) {
        (Some(path), true) => {
            if every == 0 || from != 0 {
                bail!("--every needs a number above 0, and records keyframes from the first tick");
            }
            let partial = path.with_extension("partial");
            let file = std::fs::File::create(&partial)
                .with_context(|| format!("cannot write {}", partial.display()))?;
            keyframes_out = Some((BufWriter::new(file), partial, path.clone()));
        }
        (Some(path), false) => {
            let file = std::fs::File::open(path)
                .with_context(|| format!("cannot read {}", path.display()))?;
            let lines = std::io::BufRead::lines(std::io::BufReader::new(file));
            let (file_every, keyframe) = nearest_keyframe(lines, &loaded.graph.digest, from)?;
            every = file_every;
            start = keyframe;
        }
        (None, _) => {
            if every == 0 {
                bail!("--every needs a number above 0");
            }
        }
    }
    if let Some((out, _, _)) = &mut keyframes_out {
        let head = json!({
            "format": KEYFRAMES_FORMAT,
            "graph": loaded.graph.digest,
            "host": HOST_VERSION,
            "every": every,
        });
        writeln!(out, "{head}")?;
    }
    let mut digest = ReadingsDigest::new();
    let (mut run, first) = match &start {
        Some(keyframe) => {
            for tick in 0..keyframe.tick {
                digest.add(&readings, tick);
            }
            if readings.times[keyframe.tick] != keyframe.time
                || digest.digest() != keyframe.readings
            {
                bail!(
                    "the keyframe at tick {} was taken on other readings than these",
                    keyframe.tick
                );
            }
            eprintln!("starting from the keyframe before tick {}", keyframe.tick);
            (Run::restore(loaded, options.fuel, keyframe)?, keyframe.tick)
        }
        None => (Run::start(loaded, options.fuel)?, 0),
    };
    sink.line(&header(loaded, &readings, (from, to), every))?;
    if let Sink::Write(out) = &mut sink {
        out.flush()?;
    }
    let started = Instant::now();
    let mut stopped = None;
    let mut ticks = 0;
    if loaded.has_remote() {
        let mut stdin_reader = BufReader::new(std::io::stdin().lock());
        let mut seg_start = first;
        while seg_start <= to {
            if seg_start > first && keyframes_out.is_some() && seg_start % every == 0 {
                match run.keyframe(
                    seg_start,
                    readings.times[seg_start],
                    digest.digest(),
                    options.fuel,
                ) {
                    Ok(keyframe) => {
                        if let Some((out, _, _)) = &mut keyframes_out {
                            writeln!(out, "{}", keyframe.json())?;
                        }
                    }
                    Err(stop) => {
                        sink.line(&stop.json())?;
                        stopped = Some(stop);
                        break;
                    }
                }
            }
            let seg_end = if keyframes_out.is_some() {
                let next_boundary = ((seg_start / every) + 1) * every;
                to.min(next_boundary - 1)
            } else {
                to
            };
            let (lines, seg_stop) = if options.host_calls {
                match &mut sink {
                    Sink::Write(out) => {
                        out.flush()?;
                        let mut caller = StdioHostCaller::new(&mut stdin_reader, out);
                        run.step_segment(&readings, seg_start, seg_end, options.bits, &mut caller)
                    }
                    Sink::Compare { .. } => {
                        let mut out = BufWriter::new(std::io::stdout().lock());
                        let mut caller = StdioHostCaller::new(&mut stdin_reader, &mut out);
                        run.step_segment(&readings, seg_start, seg_end, options.bits, &mut caller)
                    }
                }
            } else {
                run.step_segment(
                    &readings,
                    seg_start,
                    seg_end,
                    options.bits,
                    &mut DisabledHostCaller,
                )
            };
            for (offset, line) in lines.into_iter().enumerate() {
                let index = seg_start + offset;
                digest.add(&readings, index);
                if index >= from {
                    ticks += 1;
                    sink.line(&line)?;
                }
            }
            if let Some(stop) = seg_stop {
                sink.line(&stop.json())?;
                stopped = Some(stop);
                break;
            }
            seg_start = seg_end + 1;
        }
    } else {
        for index in first..=to {
            let outcome = if index > first && index % every == 0 {
                run.keyframe(index, readings.times[index], digest.digest(), options.fuel)
                    .map(Some)
            } else {
                Ok(None)
            };
            let outcome = outcome.and_then(|keyframe| {
                digest.add(&readings, index);
                run.step(&readings, index, options.bits)
                    .map(|line| (keyframe, line))
            });
            match outcome {
                Ok((keyframe, line)) => {
                    if let (Some(keyframe), Some((out, _, _))) = (keyframe, &mut keyframes_out) {
                        writeln!(out, "{}", keyframe.json())?;
                    }
                    if index >= from {
                        ticks += 1;
                        sink.line(&line)?;
                    }
                }
                Err(stop) => {
                    sink.line(&stop.json())?;
                    stopped = Some(stop);
                    break;
                }
            }
        }
    }
    if let Some((mut out, partial, path)) = keyframes_out {
        out.flush()?;
        drop(out);
        std::fs::rename(&partial, &path)
            .with_context(|| format!("cannot write {}", path.display()))?;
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

    fn keyframe(tick: usize) -> Keyframe {
        let mut nodes = std::collections::BTreeMap::new();
        nodes.insert("smooth".to_string(), vec![vec![1u8, 2, 255], vec![]]);
        Keyframe {
            tick,
            time: 7,
            readings: "sha256:r".into(),
            nodes,
        }
    }

    #[test]
    fn a_keyframe_reads_back_as_written() {
        let line = keyframe(250).json().to_string();
        assert_eq!(
            line,
            r#"{"nodes":{"smooth":["AQL/",""]},"readings":"sha256:r","tick":250,"time":7}"#
        );
        assert_eq!(Keyframe::parse(&line).unwrap(), keyframe(250));
        assert!(Keyframe::parse(r#"{"tick": 1}"#).is_err());
    }

    fn keyframes(lines: &[String], from: usize) -> Result<(usize, Option<Keyframe>)> {
        nearest_keyframe(lines.iter().cloned().map(Ok), "sha256:g", from)
    }

    fn file(ticks: &[usize]) -> Vec<String> {
        let head = json!({"format": KEYFRAMES_FORMAT, "graph": "sha256:g", "host": HOST_VERSION, "every": 250});
        std::iter::once(head.to_string())
            .chain(ticks.iter().map(|&t| keyframe(t).json().to_string()))
            .collect()
    }

    #[test]
    fn the_nearest_keyframe_at_or_before_the_tick_is_chosen() {
        let lines = file(&[250, 500, 750]);
        let tick = |from| keyframes(&lines, from).unwrap().1.map(|k| k.tick);
        assert_eq!(tick(100), None);
        assert_eq!(tick(250), Some(250));
        assert_eq!(tick(749), Some(500));
        assert_eq!(tick(5000), Some(750));
        assert_eq!(keyframes(&lines, 0).unwrap().0, 250);
    }

    #[test]
    fn keyframes_of_another_graph_or_out_of_order_are_refused() {
        let error = |lines: &[String]| format!("{:#}", keyframes(lines, 1000).unwrap_err());
        let mut lines = file(&[250]);
        lines[0] = lines[0].replace("sha256:g", "sha256:other");
        assert!(error(&lines).starts_with("the keyframes are of graph sha256:other"));
        assert_eq!(
            error(&file(&[500, 250])),
            "the keyframe at tick 250 is out of place for keyframes every 250 ticks"
        );
        assert_eq!(
            error(&file(&[300])),
            "the keyframe at tick 300 is out of place for keyframes every 250 ticks"
        );
        let mut lines = file(&[]);
        lines[0] = lines[0].replace("\"every\":250", "\"every\":0");
        assert_eq!(
            error(&lines),
            "the keyframes header says every 0 ticks; the interval must be above 0"
        );
        let mut lines = file(&[250]);
        lines.push("null".into());
        assert!(error(&lines).starts_with("a keyframe line has no tick"));
    }

    #[test]
    fn remote_forecast_batched_segment_matches_tick_by_tick_stream() {
        use crate::builtin_remote::{ForecastReply, HostCaller, WindowScoreReply, timestral_host};

        struct CountingCaller {
            calls: usize,
            total_series: usize,
        }
        impl HostCaller for CountingCaller {
            fn forecast(
                &mut self,
                _model: &str,
                horizon: usize,
                series: &[Vec<Option<f64>>],
            ) -> CallOutcome<ForecastReply> {
                self.calls += 1;
                self.total_series += series.len();
                let quantiles = series
                    .iter()
                    .map(|win| {
                        let base = win.iter().rev().flatten().copied().next().unwrap_or(0.0);
                        (0..horizon)
                            .map(|_| vec![base - 2.0, base, base + 2.0])
                            .collect()
                    })
                    .collect();
                CallOutcome::Ok(ForecastReply {
                    levels: vec![0.05, 0.50, 0.95],
                    quantiles,
                })
            }

            fn score_window(
                &mut self,
                _model: &str,
                windows: &[Vec<Vec<Option<f64>>>],
            ) -> CallOutcome<WindowScoreReply> {
                self.calls += 1;
                self.total_series += windows.len();
                let scores = windows
                    .iter()
                    .map(|win| {
                        let last = win.last().cloned().unwrap_or_default();
                        let a = last.first().copied().flatten().unwrap_or(0.0);
                        let b = last.get(1).copied().flatten().unwrap_or(0.0);
                        (a - b).abs()
                    })
                    .collect();
                CallOutcome::Ok(WindowScoreReply {
                    scores,
                    feature_scores: None,
                })
            }
        }

        let host = timestral_host();
        let graph_json = json!({
            "format": "aberration.graph/1",
            "title": "Timestral parity",
            "inputs": [{
                "id": "zones",
                "readings": [
                    {"source": "s", "entity": "z1", "field": "t"},
                    {"source": "s", "entity": "z2", "field": "t"}
                ]
            }],
            "nodes": [{
                "id": "fc",
                "component": format!("{}@{}", host.name, host.card.version),
                "digest": host.digest,
                "settings": {"context": 16, "horizon": 4, "stride": 4}
            }],
            "wires": [{"from": "zones", "to": "fc.x"}]
        });
        let dir =
            std::env::temp_dir().join(format!("aberration-remote-parity-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let graph_path = dir.join("graph.json");
        std::fs::write(&graph_path, graph_json.to_string()).unwrap();

        let loaded = load(&graph_path, &dir).unwrap();
        assert!(loaded.has_remote());

        let times: Vec<i64> = (0..32).map(|i| 1_700_000_000_000 + i * 1000).collect();
        let lane_data: Vec<Vec<Option<PortValue>>> = (0..32)
            .map(|i| {
                vec![
                    Some(PortValue::Number(if i == 16 { 26.0 } else { 20.0 })),
                    Some(PortValue::Number(50.0 + (i as f64) * 0.25)),
                ]
            })
            .collect();
        let readings = Readings {
            times,
            inputs: vec![lane_data],
        };

        let mut tick_run = Run::start(&loaded, 10_000_000).unwrap();
        let mut tick_caller = CountingCaller {
            calls: 0,
            total_series: 0,
        };
        let tick_lines: Vec<Value> = (0..32)
            .map(|i| {
                tick_run
                    .step_with_caller(&readings, i, false, &mut tick_caller)
                    .unwrap()
            })
            .collect();

        let mut batch_run = Run::start(&loaded, 10_000_000).unwrap();
        let mut batch_caller = CountingCaller {
            calls: 0,
            total_series: 0,
        };
        let (batch_lines, stop) =
            batch_run.step_segment(&readings, 0, 31, false, &mut batch_caller);

        let _ = std::fs::remove_dir_all(&dir);

        assert!(stop.is_none());
        assert_eq!(tick_caller.calls, 4);
        assert_eq!(batch_caller.calls, 1);
        assert_eq!(tick_caller.total_series, 8);
        assert_eq!(batch_caller.total_series, 8);
        assert_eq!(tick_lines, batch_lines);
    }

    #[test]
    fn remote_window_scorer_batched_segment_matches_tick_by_tick_stream() {
        use crate::builtin_remote::{
            ForecastReply, HostCaller, WindowScoreReply, window_scorer_host,
        };

        struct ScoringCaller {
            calls: usize,
            total_windows: usize,
        }
        impl HostCaller for ScoringCaller {
            fn forecast(
                &mut self,
                _model: &str,
                _horizon: usize,
                _series: &[Vec<Option<f64>>],
            ) -> CallOutcome<ForecastReply> {
                CallOutcome::Fatal("unexpected forecast call".into())
            }

            fn score_window(
                &mut self,
                _model: &str,
                windows: &[Vec<Vec<Option<f64>>>],
            ) -> CallOutcome<WindowScoreReply> {
                self.calls += 1;
                self.total_windows += windows.len();
                let mut scores = Vec::with_capacity(windows.len());
                let mut feature_scores = Vec::with_capacity(windows.len());
                for win in windows {
                    let last = win.last().cloned().unwrap_or_default();
                    let a = last.first().copied().flatten().unwrap_or(0.0);
                    let b = last.get(1).copied().flatten().unwrap_or(0.0);
                    let diff = (a - b).abs();
                    scores.push(diff);
                    feature_scores.push(vec![diff * 0.2, diff * 0.8]);
                }
                CallOutcome::Ok(WindowScoreReply {
                    scores,
                    feature_scores: Some(feature_scores),
                })
            }
        }

        let host = window_scorer_host();
        let graph_json = json!({
            "format": "aberration.graph/1",
            "title": "Window scorer parity",
            "inputs": [{
                "id": "pair",
                "readings": [
                    {"source": "s", "entity": "a", "field": "v"},
                    {"source": "s", "entity": "b", "field": "v"}
                ]
            }],
            "nodes": [{
                "id": "ws",
                "component": format!("{}@{}", host.name, host.card.version),
                "digest": host.digest,
                "settings": {"context": 16, "stride": 2}
            }],
            "wires": [{"from": "pair", "to": "ws.x"}]
        });
        let dir = std::env::temp_dir().join(format!(
            "aberration-window-scorer-parity-{}",
            std::process::id()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let graph_path = dir.join("graph.json");
        std::fs::write(&graph_path, graph_json.to_string()).unwrap();

        let loaded = load(&graph_path, &dir).unwrap();
        assert!(loaded.has_remote());

        let times: Vec<i64> = (0..26).map(|i| 1_700_000_000_000 + i * 1000).collect();
        let lane_data: Vec<Vec<Option<PortValue>>> = (0..26)
            .map(|i| {
                let x = 10.0 + (i as f64) * 0.5;
                let y = if i == 21 { x + 8.0 } else { x };
                vec![Some(PortValue::Number(x)), Some(PortValue::Number(y))]
            })
            .collect();
        let readings = Readings {
            times,
            inputs: vec![lane_data],
        };

        let mut tick_run = Run::start(&loaded, 10_000_000).unwrap();
        let mut tick_caller = ScoringCaller {
            calls: 0,
            total_windows: 0,
        };
        let tick_lines: Vec<Value> = (0..26)
            .map(|i| {
                tick_run
                    .step_with_caller(&readings, i, false, &mut tick_caller)
                    .unwrap()
            })
            .collect();

        let mut batch_run = Run::start(&loaded, 10_000_000).unwrap();
        let mut batch_caller = ScoringCaller {
            calls: 0,
            total_windows: 0,
        };
        let (batch_lines, stop) =
            batch_run.step_segment(&readings, 0, 25, false, &mut batch_caller);

        let _ = std::fs::remove_dir_all(&dir);

        assert!(stop.is_none());
        assert_eq!(tick_caller.calls, 6);
        assert_eq!(batch_caller.calls, 1);
        assert_eq!(tick_caller.total_windows, 6);
        assert_eq!(batch_caller.total_windows, 6);
        assert_eq!(tick_lines, batch_lines);
        assert_eq!(batch_lines[21]["ports"]["ws.score"], json!(8.0));
        assert_eq!(
            batch_lines[21]["attributions"],
            json!([{"node": "ws", "score": 8.0, "feature_scores": [1.6, 6.4]}])
        );
    }
}
