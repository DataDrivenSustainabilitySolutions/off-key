//! A pipeline as a graph of component versions, and the checks that make it
//! runnable: every wire's port types fit, widths agree, and nothing loops.
//!
//! The format is `aberration.graph/1`, described in `components/README.md`.

use crate::engine::{Card, PortType, Shape};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap};

pub const FORMAT: &str = "aberration.graph/1";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Graph {
    pub format: String,
    pub title: String,
    pub inputs: Vec<Input>,
    pub nodes: Vec<Node>,
    pub wires: Vec<Wire>,
    /// The sha256 of the graph's canonical JSON, as it was read.
    #[serde(skip)]
    pub digest: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Input {
    pub id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reading: Option<Reading>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub readings: Option<Vec<Reading>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Reading {
    pub source: String,
    pub entity: String,
    pub field: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Node {
    pub id: String,
    /// `name@version`: the library file `name.wasm`, whose card has `version`.
    pub component: String,
    /// `sha256:` and the hex digest of the `.wasm` file.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub digest: Option<String>,
    #[serde(default)]
    pub settings: Map<String, Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Wire {
    pub from: String,
    pub to: String,
}

impl Graph {
    pub fn parse(text: &str) -> Result<Graph, String> {
        let invalid = |error: serde_json::Error| format!("the graph is not valid: {error}");
        let value: Value = serde_json::from_str(text).map_err(invalid)?;
        let digest = sha256(canonical(&value).as_bytes());
        let mut graph: Graph = serde_json::from_value(value).map_err(invalid)?;
        graph.digest = digest;
        if graph.format != FORMAT {
            return Err(format!(
                "the graph's format is {:?}; this host reads {FORMAT:?}",
                graph.format
            ));
        }
        Ok(graph)
    }
}

/// JSON in the canonical form of RFC 8785 (JCS): keys sorted by their UTF-16
/// code units, no whitespace, and numbers as JavaScript writes them, so the
/// composer can compute the same digest with `JSON.stringify`.
pub fn canonical(value: &Value) -> String {
    let mut out = String::new();
    write_canonical(value, &mut out);
    out
}

fn write_canonical(value: &Value, out: &mut String) {
    match value {
        Value::Object(map) => {
            let mut entries: Vec<(&String, &Value)> = map.iter().collect();
            entries.sort_by(|(a, _), (b, _)| a.encode_utf16().cmp(b.encode_utf16()));
            out.push('{');
            for (i, (key, value)) in entries.into_iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                out.push_str(&Value::String(key.clone()).to_string());
                out.push(':');
                write_canonical(value, out);
            }
            out.push('}');
        }
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_canonical(item, out);
            }
            out.push(']');
        }
        Value::Number(number) => out.push_str(&javascript_number(
            number.as_f64().expect("a JSON number is finite"),
        )),
        other => out.push_str(&other.to_string()),
    }
}

/// A finite number as JavaScript's `Number.prototype.toString` writes it.
fn javascript_number(x: f64) -> String {
    if x == 0.0 {
        return "0".into();
    }
    // Shortest digits that read back as x, and the decimal exponent.
    let scientific = format!("{:e}", x.abs());
    let (mantissa, exponent) = scientific.split_once('e').expect("{:e} has an exponent");
    let digits: String = mantissa.chars().filter(|c| *c != '.').collect();
    let k = digits.len() as i32;
    let n = exponent.parse::<i32>().expect("an integer exponent") + 1;
    let sign = if x < 0.0 { "-" } else { "" };
    let body = if k <= n && n <= 21 {
        format!("{digits}{}", "0".repeat((n - k) as usize))
    } else if 0 < n && n <= 21 {
        format!("{}.{}", &digits[..n as usize], &digits[n as usize..])
    } else if -6 < n && n <= 0 {
        format!("0.{}{digits}", "0".repeat((-n) as usize))
    } else {
        let e = n - 1;
        let e = if e >= 0 {
            format!("+{e}")
        } else {
            e.to_string()
        };
        if k == 1 {
            format!("{digits}e{e}")
        } else {
            format!("{}.{}e{e}", &digits[..1], &digits[1..])
        }
    };
    format!("{sign}{body}")
}

pub fn sha256(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    let hex: String = digest.iter().map(|byte| format!("{byte:02x}")).collect();
    format!("sha256:{hex}")
}

/// How many features a wire carries.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Width {
    /// `n` features, each its own value.
    Lanes(usize),
    /// A joint `features` output: a vector whose length is only known when
    /// it runs.
    Vector,
}

/// What flows on one wire: its port type and width.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Kind {
    pub port_type: PortType,
    pub width: Width,
}

/// Where a node's input comes from: an index into the tick's values, which
/// hold the graph inputs first and then every node's outputs in run order.
pub type Slot = usize;

/// A graph whose wires all fit, with its nodes in the order they run.
#[derive(Debug)]
pub struct Layout {
    /// The graph inputs, in the graph's order; input `i` is slot `i`.
    pub inputs: Vec<InputLayout>,
    /// Nodes in run order.
    pub nodes: Vec<NodeLayout>,
    /// Every slot's kind and its key in the recording: the input `id` or
    /// `node.port`.
    pub slots: Vec<(String, Kind)>,
}

#[derive(Debug)]
pub struct InputLayout {
    pub id: String,
    /// The replay CSV's columns for this input, one per feature.
    pub columns: Vec<String>,
}

#[derive(Debug)]
pub struct NodeLayout {
    /// The node's index in the graph's `nodes`.
    pub index: usize,
    pub id: String,
    /// How many instances run: the width of the widest per-feature input.
    pub instances: usize,
    /// One slot per input port of the card.
    pub inputs: Vec<Slot>,
    /// The first of the node's output slots; output `k` is `outputs + k`.
    pub outputs: Slot,
}

/// Check that the graph is runnable with these cards, one per node in the
/// graph's order. Gives every problem found, in plain words.
pub fn lay_out(graph: &Graph, cards: &[Card]) -> Result<Layout, Vec<String>> {
    let mut problems = Vec::new();
    let mut ids: HashMap<&str, usize> = HashMap::new();
    for id in graph
        .inputs
        .iter()
        .map(|input| &input.id)
        .chain(graph.nodes.iter().map(|node| &node.id))
    {
        let plain = |c: char| c.is_ascii_alphanumeric() || c == '_' || c == '-';
        if id.is_empty() || !id.chars().all(plain) {
            problems.push(format!(
                "{id:?} is not a usable id: use letters, digits, _ and -"
            ));
        }
        *ids.entry(id).or_default() += 1;
    }
    let mut repeated: Vec<_> = ids
        .iter()
        .filter(|(_, n)| **n > 1)
        .map(|(id, _)| *id)
        .collect();
    repeated.sort();
    for id in repeated {
        problems.push(format!("the id {id:?} is used more than once"));
    }

    let mut inputs = Vec::new();
    let mut input_kinds = Vec::new();
    for input in &graph.inputs {
        let (columns, kind) = match (&input.reading, &input.readings) {
            (Some(_), None) => (
                vec![input.id.clone()],
                Kind {
                    port_type: PortType::Value,
                    width: Width::Lanes(1),
                },
            ),
            (None, Some(readings)) if !readings.is_empty() => (
                (0..readings.len())
                    .map(|i| format!("{}[{i}]", input.id))
                    .collect(),
                Kind {
                    port_type: PortType::Features,
                    width: Width::Lanes(readings.len()),
                },
            ),
            (None, Some(_)) => {
                problems.push(format!(
                    "input {:?} names an empty list of readings",
                    input.id
                ));
                continue;
            }
            _ => {
                problems.push(format!(
                    "input {:?} must name either one reading or a list of readings",
                    input.id
                ));
                continue;
            }
        };
        inputs.push(InputLayout {
            id: input.id.clone(),
            columns,
        });
        input_kinds.push((input.id.clone(), kind));
    }
    if !problems.is_empty() {
        return Err(problems);
    }

    let node_index: HashMap<&str, usize> = graph
        .nodes
        .iter()
        .enumerate()
        .map(|(i, node)| (node.id.as_str(), i))
        .collect();

    // Resolve each wire to (feeding end, fed node, fed input port).
    enum End {
        Input(usize),
        Output(usize, usize),
    }
    let mut feeds: Vec<Vec<Option<End>>> = cards
        .iter()
        .map(|card| card.inputs.iter().map(|_| None).collect())
        .collect();
    for wire in &graph.wires {
        let from = match wire.from.split_once('.') {
            None => match graph.inputs.iter().position(|input| input.id == wire.from) {
                Some(i) => Some(End::Input(i)),
                None => {
                    problems.push(format!(
                        "a wire starts at {:?}, which is no graph input; an output is written node.port",
                        wire.from
                    ));
                    None
                }
            },
            Some((node, port)) => match node_index.get(node) {
                None => {
                    problems.push(format!(
                        "a wire starts at {:?}: there is no node {node:?}",
                        wire.from
                    ));
                    None
                }
                Some(&n) => match cards[n].outputs.iter().position(|p| p.name == port) {
                    Some(k) => Some(End::Output(n, k)),
                    None => {
                        problems.push(format!(
                            "a wire starts at {:?}: {node} has no output {port:?}; it has {}",
                            wire.from,
                            names(cards[n].outputs.iter().map(|p| p.name.as_str()))
                        ));
                        None
                    }
                },
            },
        };
        let to = match wire.to.split_once('.') {
            None => {
                problems.push(format!(
                    "a wire ends at {:?}; it must end at an input port, written node.port",
                    wire.to
                ));
                None
            }
            Some((node, port)) => match node_index.get(node) {
                None => {
                    problems.push(format!(
                        "a wire ends at {:?}: there is no node {node:?}",
                        wire.to
                    ));
                    None
                }
                Some(&n) => match cards[n].inputs.iter().position(|p| p.name == port) {
                    Some(k) => Some((n, k)),
                    None => {
                        problems.push(format!(
                            "a wire ends at {:?}: {node} has no input {port:?}; it has {}",
                            wire.to,
                            names(cards[n].inputs.iter().map(|p| p.name.as_str()))
                        ));
                        None
                    }
                },
            },
        };
        if let (Some(from), Some((n, k))) = (from, to) {
            if feeds[n][k].is_some() {
                problems.push(format!("{} gets more than one wire", wire.to));
            } else {
                feeds[n][k] = Some(from);
            }
        }
    }
    for (n, card) in cards.iter().enumerate() {
        for (k, port) in card.inputs.iter().enumerate() {
            if feeds[n][k].is_none() {
                problems.push(format!("{}.{} has no wire", graph.nodes[n].id, port.name));
            }
        }
    }
    if !problems.is_empty() {
        return Err(problems);
    }
    let feeds: Vec<Vec<End>> = feeds
        .into_iter()
        .map(|ports| ports.into_iter().map(Option::unwrap).collect())
        .collect();

    // Order: Kahn's algorithm, taking ready nodes in the graph's order.
    let mut waiting: Vec<usize> = feeds
        .iter()
        .map(|ports| {
            let mut from: Vec<usize> = ports
                .iter()
                .filter_map(|end| match end {
                    End::Output(n, _) => Some(*n),
                    End::Input(_) => None,
                })
                .collect();
            from.sort();
            from.dedup();
            from.len()
        })
        .collect();
    let mut order = Vec::with_capacity(cards.len());
    let mut done = vec![false; cards.len()];
    while order.len() < cards.len() {
        let Some(next) = (0..cards.len()).find(|&n| !done[n] && waiting[n] == 0) else {
            let mut stuck: Vec<&str> = (0..cards.len())
                .filter(|&n| !done[n])
                .map(|n| graph.nodes[n].id.as_str())
                .collect();
            stuck.sort();
            return Err(vec![format!(
                "the graph loops: {} feed each other",
                names(stuck.into_iter())
            )]);
        };
        done[next] = true;
        order.push(next);
        for (n, ports) in feeds.iter().enumerate() {
            if !done[n]
                && ports
                    .iter()
                    .any(|end| matches!(end, End::Output(m, _) if *m == next))
            {
                waiting[n] -= 1;
            }
        }
    }

    // Kinds, in run order.
    let mut slots: Vec<(String, Kind)> = input_kinds;
    let mut first_output: Vec<Slot> = vec![0; cards.len()];
    let mut nodes = Vec::with_capacity(cards.len());
    for &n in &order {
        let node = &graph.nodes[n];
        let card = &cards[n];
        let mut input_slots = Vec::with_capacity(card.inputs.len());
        let mut instances = 1;
        let mut widths: BTreeMap<usize, String> = BTreeMap::new();
        for (port, end) in card.inputs.iter().zip(&feeds[n]) {
            let slot = match *end {
                End::Input(i) => i,
                End::Output(m, k) => first_output[m] + k,
            };
            input_slots.push(slot);
            let (from, kind) = &slots[slot];
            let at = format!("{}.{}", node.id, port.name);
            if !fits(kind.port_type, port.port_type) {
                problems.push(format!(
                    "{from} gives {}, which {at} does not take: it takes {}",
                    type_name(kind.port_type),
                    type_name(port.port_type)
                ));
                continue;
            }
            match (port.shape, kind.width) {
                (Shape::PerFeature, Width::Lanes(width)) => {
                    if width > 1 {
                        widths.entry(width).or_insert(at);
                        instances = width;
                    }
                }
                (Shape::PerFeature, Width::Vector) => problems.push(format!(
                    "{from} gives a vector whose length is only known when it runs, so it cannot feed {at}, which takes one feature at a time; feed it to a joint port"
                )),
                (Shape::Joint, Width::Lanes(width)) => {
                    if port.port_type != PortType::Features && width > 1 {
                        problems.push(format!(
                            "{at} takes one {}, but {from} carries {width} features",
                            type_name(port.port_type)
                        ));
                    }
                }
                (Shape::Joint, Width::Vector) => {}
            }
        }
        if widths.len() > 1 {
            let described: Vec<String> = widths
                .iter()
                .map(|(width, at)| format!("{at} gets {width} features"))
                .collect();
            problems.push(format!(
                "{} cannot run once per feature: {}",
                node.id,
                described.join(", ")
            ));
        }
        first_output[n] = slots.len();
        for port in &card.outputs {
            let width = match (port.shape, port.port_type) {
                (Shape::PerFeature, _) => Width::Lanes(instances),
                (Shape::Joint, PortType::Features) if instances == 1 => Width::Vector,
                (Shape::Joint, _) if instances == 1 => Width::Lanes(1),
                (Shape::Joint, _) => {
                    problems.push(format!(
                        "{} runs once for each of {instances} features, so its joint output {} would give {instances} values where it gives one",
                        node.id, port.name
                    ));
                    Width::Lanes(1)
                }
            };
            slots.push((
                format!("{}.{}", node.id, port.name),
                Kind {
                    port_type: port.port_type,
                    width,
                },
            ));
        }
        nodes.push(NodeLayout {
            index: n,
            id: node.id.clone(),
            instances,
            inputs: input_slots,
            outputs: first_output[n],
        });
    }
    if !problems.is_empty() {
        return Err(problems);
    }
    Ok(Layout {
        inputs,
        nodes,
        slots,
    })
}

/// Whether a wire carrying `from` may feed a port that takes `to`: the same
/// type, or a value into features.
pub fn fits(from: PortType, to: PortType) -> bool {
    from == to || (from == PortType::Value && to == PortType::Features)
}

pub fn type_name(port_type: PortType) -> &'static str {
    match port_type {
        PortType::Value => "value",
        PortType::Features => "features",
        PortType::Score => "score",
        PortType::PValue => "p-value",
        PortType::Event => "event",
        PortType::Alarm => "alarm",
    }
}

fn names<'a>(names: impl Iterator<Item = &'a str>) -> String {
    let names: Vec<&str> = names.collect();
    if names.is_empty() {
        "none".into()
    } else {
        names.join(", ")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::{Port, Role};

    fn port(name: &str, port_type: PortType, shape: Shape) -> Port {
        Port {
            name: name.into(),
            description: String::new(),
            port_type,
            shape,
        }
    }

    fn card(inputs: Vec<Port>, outputs: Vec<Port>) -> Card {
        Card {
            title: String::new(),
            description: String::new(),
            role: Role::Transform,
            category: "test".into(),
            version: "0.1.0".into(),
            inputs,
            outputs,
            settings: vec![],
            learns: false,
        }
    }

    fn per_feature(input: PortType, output: PortType) -> Card {
        card(
            vec![port("x", input, Shape::PerFeature)],
            vec![port("y", output, Shape::PerFeature)],
        )
    }

    fn graph(text: &str) -> Graph {
        Graph::parse(text).unwrap()
    }

    fn chain(readings: usize, wires: &[(&str, &str)], nodes: &[&str]) -> Graph {
        let input = if readings == 1 {
            r#""reading": {"source": "s", "entity": "e", "field": "f"}"#.to_string()
        } else {
            let one = r#"{"source": "s", "entity": "e", "field": "f"}"#;
            format!(r#""readings": [{}]"#, vec![one; readings].join(","))
        };
        let nodes: Vec<String> = nodes
            .iter()
            .map(|id| format!(r#"{{"id": "{id}", "component": "c@0.1.0"}}"#))
            .collect();
        let wires: Vec<String> = wires
            .iter()
            .map(|(from, to)| format!(r#"{{"from": "{from}", "to": "{to}"}}"#))
            .collect();
        graph(&format!(
            r#"{{"format": "aberration.graph/1", "title": "t", "inputs": [{{"id": "temp", {input}}}],
               "nodes": [{}], "wires": [{}]}}"#,
            nodes.join(","),
            wires.join(",")
        ))
    }

    #[test]
    fn a_chain_runs_in_order_and_broadcasts() {
        let g = chain(3, &[("b.y", "a.x"), ("temp", "b.x")], &["a", "b"]);
        let cards = vec![
            per_feature(PortType::Features, PortType::Event),
            per_feature(PortType::Features, PortType::Features),
        ];
        let layout = lay_out(&g, &cards).unwrap();
        let order: Vec<&str> = layout.nodes.iter().map(|n| n.id.as_str()).collect();
        assert_eq!(order, ["b", "a"]);
        assert!(layout.nodes.iter().all(|n| n.instances == 3));
        let keys: Vec<&str> = layout.slots.iter().map(|(k, _)| k.as_str()).collect();
        assert_eq!(keys, ["temp", "b.y", "a.y"]);
        assert_eq!(layout.inputs[0].columns, ["temp[0]", "temp[1]", "temp[2]"]);
    }

    #[test]
    fn a_loop_is_refused() {
        let g = chain(1, &[("a.y", "b.x"), ("b.y", "a.x")], &["a", "b"]);
        let cards = vec![
            per_feature(PortType::Features, PortType::Features),
            per_feature(PortType::Features, PortType::Features),
        ];
        assert_eq!(
            lay_out(&g, &cards).unwrap_err(),
            ["the graph loops: a, b feed each other"]
        );
    }

    #[test]
    fn port_types_must_fit() {
        let g = chain(1, &[("temp", "a.x"), ("a.y", "b.x")], &["a", "b"]);
        let cards = vec![
            per_feature(PortType::Features, PortType::Score),
            per_feature(PortType::PValue, PortType::Event),
        ];
        assert_eq!(
            lay_out(&g, &cards).unwrap_err(),
            ["a.y gives score, which b.x does not take: it takes p-value"]
        );
        assert!(fits(PortType::Value, PortType::Features));
        assert!(!fits(PortType::Features, PortType::Value));
        assert!(!fits(PortType::Score, PortType::Features));
    }

    #[test]
    fn wires_must_name_real_ports_and_every_input_needs_one() {
        let g = chain(
            1,
            &[
                ("temp", "a.z"),
                ("nowhere", "a.x"),
                ("temp", "a.x"),
                ("temp", "a.x"),
            ],
            &["a"],
        );
        let cards = vec![per_feature(PortType::Features, PortType::Features)];
        assert_eq!(
            lay_out(&g, &cards).unwrap_err(),
            [
                "a wire ends at \"a.z\": a has no input \"z\"; it has x",
                "a wire starts at \"nowhere\", which is no graph input; an output is written node.port",
                "a.x gets more than one wire",
            ]
        );
        let g = chain(1, &[], &["a"]);
        assert_eq!(lay_out(&g, &cards).unwrap_err(), ["a.x has no wire"]);
    }

    #[test]
    fn two_widths_on_one_node_are_refused() {
        let g = graph(
            r#"{"format": "aberration.graph/1", "title": "t",
                "inputs": [
                    {"id": "p", "readings": [{"source": "s", "entity": "e", "field": "a"}, {"source": "s", "entity": "e", "field": "b"}]},
                    {"id": "q", "readings": [{"source": "s", "entity": "e", "field": "a"}, {"source": "s", "entity": "e", "field": "b"}, {"source": "s", "entity": "e", "field": "c"}]},
                    {"id": "r", "reading": {"source": "s", "entity": "e", "field": "a"}}
                ],
                "nodes": [{"id": "n", "component": "c@0.1.0"}, {"id": "m", "component": "c@0.1.0"}],
                "wires": [{"from": "p", "to": "n.a"}, {"from": "q", "to": "n.b"},
                          {"from": "p", "to": "m.a"}, {"from": "r", "to": "m.b"}]}"#,
        );
        let two = card(
            vec![
                port("a", PortType::Features, Shape::PerFeature),
                port("b", PortType::Features, Shape::PerFeature),
            ],
            vec![port("y", PortType::Features, Shape::PerFeature)],
        );
        assert_eq!(
            lay_out(&g, &[two.clone(), two.clone()]).unwrap_err(),
            ["n cannot run once per feature: n.a gets 2 features, n.b gets 3 features"]
        );
    }

    #[test]
    fn joint_ports_see_the_whole_wire() {
        let joint = card(
            vec![port("x", PortType::Features, Shape::Joint)],
            vec![port("v", PortType::Features, Shape::Joint)],
        );
        let g = chain(3, &[("temp", "a.x"), ("a.v", "b.x")], &["a", "b"]);
        let layout = lay_out(&g, &[joint.clone(), joint.clone()]).unwrap();
        assert!(layout.nodes.iter().all(|n| n.instances == 1));
        assert_eq!(layout.slots[1].1.width, Width::Vector);

        let g = chain(3, &[("temp", "a.x"), ("a.v", "b.x")], &["a", "b"]);
        let after = per_feature(PortType::Features, PortType::Features);
        assert_eq!(
            lay_out(&g, &[joint, after]).unwrap_err(),
            [
                "a.v gives a vector whose length is only known when it runs, so it cannot feed b.x, which takes one feature at a time; feed it to a joint port"
            ]
        );

        let score = card(
            vec![port("x", PortType::Features, Shape::PerFeature)],
            vec![port("s", PortType::Score, Shape::Joint)],
        );
        let g = chain(3, &[("temp", "a.x")], &["a"]);
        assert_eq!(
            lay_out(&g, &[score]).unwrap_err(),
            [
                "a runs once for each of 3 features, so its joint output s would give 3 values where it gives one"
            ]
        );
    }

    #[test]
    fn ids_must_be_unique_and_plain() {
        let g = chain(1, &[], &["temp", "a.b"]);
        let cards = vec![
            per_feature(PortType::Features, PortType::Features),
            per_feature(PortType::Features, PortType::Features),
        ];
        assert_eq!(
            lay_out(&g, &cards).unwrap_err(),
            [
                "\"a.b\" is not a usable id: use letters, digits, _ and -",
                "the id \"temp\" is used more than once"
            ]
        );
    }

    #[test]
    fn numbers_are_written_as_javascript_does() {
        let cases = [
            ("3.0", "3"),
            ("-0.0", "0"),
            ("0.1", "0.1"),
            ("123.456", "123.456"),
            ("1e21", "1e+21"),
            ("1.5e21", "1.5e+21"),
            ("1e20", "100000000000000000000"),
            ("0.000001", "0.000001"),
            ("1e-7", "1e-7"),
            ("-2.5e-8", "-2.5e-8"),
            ("12", "12"),
            ("9007199254740993", "9007199254740992"),
        ];
        for (given, written) in cases {
            let value: Value = serde_json::from_str(given).unwrap();
            assert_eq!(canonical(&value), written, "{given}");
        }
        let value: Value = serde_json::from_str(r#"{"b": [1, {"é": "x\n"}], "a": true}"#).unwrap();
        assert_eq!(canonical(&value), r#"{"a":true,"b":[1,{"é":"x\n"}]}"#);
    }

    #[test]
    fn the_digest_is_of_the_canonical_json() {
        let g = graph(
            r#"{"title": "t", "format": "aberration.graph/1", "wires": [], "nodes": [],
                "inputs": [{"id": "temp", "reading": {"source": "s", "entity": "e", "field": "f"}}]}"#,
        );
        // Python: hashlib.sha256(json.dumps(g, sort_keys=True,
        //     separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        assert_eq!(
            g.digest,
            "sha256:0684470730e3cf90d57de2b539f7c8bff67b4beae8d4275f78844a6901412d52"
        );
    }
}
