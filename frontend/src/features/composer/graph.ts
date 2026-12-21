import type { PromotionView } from "@/types/api.generated";

/**
 * The graph format a pipeline of components is saved in (`aberration.graph/1`), and the rules
 * the composer checks before a wire may be drawn. The host checks the same rules again; the
 * composer only refuses early so a member never draws a graph the host would turn down.
 */

export const GRAPH_FORMAT = "aberration.graph/1";

export type PortType = "value" | "features" | "score" | "p-value" | "event" | "alarm";
type Shape = "per-feature" | "joint";
export type Role = "transform" | "model" | "calibrator" | "rule" | "post-processing";

export type Port = { name: string; description: string; type: PortType; shape: Shape };

type SettingKind =
  | { integer: { min: number; max: number; default: number } }
  | { number: { min: number; max: number; default: number } }
  | { boolean: { default: boolean } }
  | { choice: { options: string[]; default: string } };

export type SettingSpec = { name: string; description: string; kind: SettingKind };
export type SettingValue = number | boolean | string;

/** A component's card, as `aberration-host describe` prints it. */
type Card = {
  title: string;
  description: string;
  role: Role;
  category: string;
  version: string;
  inputs: Port[];
  outputs: Port[];
  settings: SettingSpec[];
  learns: boolean;
};

/** Who wrote a component. An agent's components carry a visible mark wherever they are drawn. */
type Author = { kind: "member" | "agent"; name: string };

export type ComponentStage = "draft" | "tested" | "reviewed" | "live";
export type PromotionTarget = "shadow" | "live";

/** One version of a component in the library: its card and where it came from. */
export type LibraryEntry = {
  /** `name@version`, as a graph names it. */
  component: string;
  /** `sha256:` and the hex digest of the component's `.wasm` file. */
  digest: string;
  card: Card;
  author: Author;
  builtIn: boolean;
  source: { path: string; text: string };
  /** Execution runtime (`"wasm"` by default, `"remote-forecast"` or `"remote-inference"` for host-backed models). */
  runtime?: string;
  /** Library record id and review standing, present for server-backed components. */
  id?: string;
  stage?: ComponentStage;
  reviewedFor?: PromotionTarget[];
  promotions?: PromotionView[];
};

export type Reading = { source: string; entity: string; field: string };
export type GraphInput = { id: string; reading: Reading } | { id: string; readings: Reading[] };
type GraphNode = { id: string; component: string; digest: string; settings: Record<string, SettingValue> };
export type Wire = { from: string; to: string };

export type Graph = {
  format: typeof GRAPH_FORMAT;
  title: string;
  inputs: GraphInput[];
  nodes: GraphNode[];
  wires: Wire[];
};

/** What leaves a graph input or an output port: its type, shape and width, where known. */
export type Outlet = { type: PortType; shape: Shape; width: number | undefined };

export const inputReadings = (input: GraphInput): Reading[] => "readings" in input ? input.readings : [input.reading];

export const portRef = (node: string, port: string) => `${node}.${port}`;

export function splitRef(ref: string): { node: string; port?: string } {
  const dot = ref.indexOf(".");
  return dot < 0 ? { node: ref } : { node: ref.slice(0, dot), port: ref.slice(dot + 1) };
}

/** A value is a one-feature vector, so it may go into a features port; nothing else crosses types. */
export const fits = (from: PortType, to: PortType) => from === to || (from === "value" && to === "features");

export type Library = Map<string, LibraryEntry>;

export const libraryOf = (entries: LibraryEntry[]): Library => new Map(entries.map(entry => [entry.component, entry]));

const cardOf = (graph: Graph, library: Library, nodeId: string) => {
  const node = graph.nodes.find(item => item.id === nodeId);
  return node && library.get(node.component)?.card;
};

/** Nodes in the order they run: each after everything it reads, otherwise in the order of `nodes`. */
export function runOrder(graph: Graph): string[] | undefined {
  const ids = graph.nodes.map(node => node.id);
  const after = new Map(ids.map(id => [id, new Set<string>()]));
  for (const wire of graph.wires) {
    const from = splitRef(wire.from).node;
    const to = splitRef(wire.to).node;
    if (after.has(from) && after.has(to)) after.get(to)!.add(from);
  }
  const done: string[] = [];
  const placed = new Set<string>();
  while (done.length < ids.length) {
    const next = ids.find(id => !placed.has(id) && [...after.get(id)!].every(dependency => placed.has(dependency)));
    if (!next) return undefined;
    placed.add(next);
    done.push(next);
  }
  return done;
}

const wiresInto = (graph: Graph, nodeId: string) => graph.wires.filter(wire => splitRef(wire.to).node === nodeId);

export type Widths = {
  /** What leaves each graph input and output port, keyed by `id` or `node.port`. */
  outlets: Map<string, Outlet>;
  /** How many instances each node runs as. */
  instances: Map<string, number>;
  /** Per node, the rules its wires break, in plain words. */
  problems: Map<string, string[]>;
};

/** The width of every wire, following the broadcasting rules: a per-feature node runs once per feature. */
export function widths(graph: Graph, library: Library): Widths {
  const outlets = new Map<string, Outlet>();
  const instances = new Map<string, number>();
  const problems = new Map<string, string[]>();
  for (const input of graph.inputs) {
    outlets.set(input.id, "readings" in input
      ? { type: "features", shape: "joint", width: input.readings.length }
      : { type: "value", shape: "per-feature", width: 1 });
  }
  for (const id of runOrder(graph) ?? graph.nodes.map(node => node.id)) {
    const card = cardOf(graph, library, id);
    if (!card) continue;
    const found: string[] = [];
    const incoming = wiresInto(graph, id);
    const arriving = (port: Port) => {
      const wire = incoming.find(item => splitRef(item.to).port === port.name);
      return wire && outlets.get(wire.from);
    };
    let width = 1;
    for (const port of card.inputs.filter(item => item.shape === "per-feature")) {
      const outlet = arriving(port);
      if (!outlet) continue;
      if (outlet.width === undefined) {
        found.push(`${port.name} reads a vector of unknown length; only a joint port can take it.`);
      } else if (outlet.width > 1) {
        if (width > 1 && width !== outlet.width) found.push(`Its inputs carry ${width} and ${outlet.width} features; they must match.`);
        width = Math.max(width, outlet.width);
      }
    }
    for (const port of card.inputs.filter(item => item.shape === "joint")) {
      const outlet = arriving(port);
      if (outlet && port.type !== "features" && outlet.width !== 1) {
        found.push(`${port.name} takes one ${typeName(port.type)}, but its wire carries ${outlet.width ?? "an unknown number of"}.`);
      }
    }
    instances.set(id, width);
    for (const port of card.outputs) {
      const ref = portRef(id, port.name);
      if (port.shape === "per-feature") outlets.set(ref, { type: port.type, shape: port.shape, width });
      else if (port.type === "features") outlets.set(ref, { type: port.type, shape: port.shape, width: undefined });
      else {
        if (width > 1) found.push(`It runs once per feature, so it cannot give one ${typeName(port.type)} on ${port.name}.`);
        outlets.set(ref, { type: port.type, shape: port.shape, width: 1 });
      }
    }
    if (found.length) problems.set(id, found);
  }
  return { outlets, instances, problems };
}

const TYPE_NAMES: Record<PortType, [string, string]> = {
  value: ["value", "values"],
  features: ["feature", "features"],
  score: ["score", "scores"],
  "p-value": ["p-value", "p-values"],
  event: ["event", "events"],
  alarm: ["alarm", "alarms"],
};

export const typeName = (type: PortType, count = 1) => TYPE_NAMES[type][count === 1 ? 0 : 1];

/** What a wire carries, in words: "3 features", "1 value", "features" when the length is not known. */
export function shapeLabel(outlet: Outlet): string {
  if (outlet.width === undefined) return `${typeName(outlet.type, 2)} of any length`;
  return `${outlet.width} ${typeName(outlet.type, outlet.width)}`;
}

/** Whether `to` is upstream of, or the same node as, `from`: a wire from `from` to `to` would close a loop. */
function reaches(graph: Graph, from: string, to: string) {
  const seen = new Set<string>();
  const stack = [from];
  while (stack.length) {
    const at = stack.pop()!;
    if (at === to) return true;
    if (seen.has(at)) continue;
    seen.add(at);
    for (const wire of wiresInto(graph, at)) stack.push(splitRef(wire.from).node);
  }
  return false;
}

/** The port a ref leads out of, if there is one. */
function outletPort(graph: Graph, library: Library, ref: string): Outlet | undefined {
  const { node, port } = splitRef(ref);
  if (port === undefined) {
    const input = graph.inputs.find(item => item.id === node);
    return input && ("readings" in input ? { type: "features", shape: "joint", width: input.readings.length }
      : { type: "value", shape: "per-feature", width: 1 });
  }
  const found = cardOf(graph, library, node)?.outputs.find(item => item.name === port);
  return found && { type: found.type, shape: found.shape, width: undefined };
}

function inletPort(graph: Graph, library: Library, ref: string): Port | undefined {
  const { node, port } = splitRef(ref);
  return port === undefined ? undefined : cardOf(graph, library, node)?.inputs.find(item => item.name === port);
}

/** Why a wire from `from` to `to` may not be drawn, in plain words; null when it may. */
export function wireIssue(graph: Graph, library: Library, from: string, to: string): string | null {
  const outlet = outletPort(graph, library, from);
  const inlet = inletPort(graph, library, to);
  if (!outlet || !inlet) return "One end of this wire is not a known port.";
  if (!fits(outlet.type, inlet.type)) {
    return `This port takes ${typeName(inlet.type, 2)}, not ${typeName(outlet.type, 2)}.`;
  }
  if (reaches(graph, splitRef(from).node, splitRef(to).node)) return "This wire would make a loop.";
  const before = widths(graph, library).problems;
  const after = widths(connect(graph, from, to), library).problems;
  for (const [node, messages] of after) {
    const added = messages.find(message => !(before.get(node) ?? []).includes(message));
    if (added) return node === splitRef(to).node ? added : `${node}: ${added}`;
  }
  return null;
}

/** Every graph input and output port that could feed the input port `to`. */
export function feeders(graph: Graph, library: Library, to: string): string[] {
  const outlets = [
    ...graph.inputs.map(input => input.id),
    ...graph.nodes.flatMap(node => (library.get(node.component)?.card.outputs ?? []).map(port => portRef(node.id, port.name))),
  ];
  return outlets.filter(from => wireIssue(graph, library, from, to) === null);
}

/** The graph with a wire from `from` to `to`, replacing whatever fed `to` before. */
export function connect(graph: Graph, from: string, to: string): Graph {
  return { ...graph, wires: [...graph.wires.filter(wire => wire.to !== to), { from, to }] };
}

export function disconnect(graph: Graph, wire: Wire): Graph {
  return { ...graph, wires: graph.wires.filter(item => item.from !== wire.from || item.to !== wire.to) };
}

/** The graph without a node or input and every wire that touched it. */
export function removeItem(graph: Graph, id: string): Graph {
  const touches = (ref: string) => splitRef(ref).node === id;
  return {
    ...graph,
    inputs: graph.inputs.filter(input => input.id !== id),
    nodes: graph.nodes.filter(node => node.id !== id),
    wires: graph.wires.filter(wire => !touches(wire.from) && !touches(wire.to)),
  };
}

const defaultSetting = (spec: SettingSpec): SettingValue => {
  const kind = spec.kind;
  if ("integer" in kind) return kind.integer.default;
  if ("number" in kind) return kind.number.default;
  if ("boolean" in kind) return kind.boolean.default;
  return kind.choice.default;
};

/** A new node for a library entry, with every setting at its default and an id not yet taken. */
export function addNode(graph: Graph, entry: LibraryEntry): { graph: Graph; id: string } {
  const taken = new Set([...graph.inputs.map(input => input.id), ...graph.nodes.map(node => node.id)]);
  const base = entry.card.category.replace(/[^a-z0-9-]/gi, "-").toLowerCase() || "step";
  let id = base;
  for (let n = 2; taken.has(id); n += 1) id = `${base}-${n}`;
  const node: GraphNode = {
    id,
    component: entry.component,
    digest: entry.digest,
    settings: Object.fromEntries(entry.card.settings.map(spec => [spec.name, defaultSetting(spec)])),
  };
  return { graph: { ...graph, nodes: [...graph.nodes, node] }, id };
}

/** Why a setting's value is not allowed, in plain words; undefined when it is. */
export function settingIssue(spec: SettingSpec, value: SettingValue | undefined): string | undefined {
  if (value === undefined) return undefined;
  const kind = spec.kind;
  if ("integer" in kind || "number" in kind) {
    const range = "integer" in kind ? kind.integer : kind.number;
    if (typeof value !== "number" || !Number.isFinite(value)) return "Give a number.";
    if ("integer" in kind && !Number.isInteger(value)) return "Give a whole number.";
    if (value < range.min || value > range.max) return `Give a number from ${range.min} to ${range.max}.`;
    return undefined;
  }
  if ("boolean" in kind) return typeof value === "boolean" ? undefined : "Choose on or off.";
  return kind.choice.options.includes(String(value)) ? undefined : `Choose one of ${kind.choice.options.join(", ")}.`;
}

export type GraphIssue = { node?: string; message: string };

/** Everything that keeps the host from running this graph, in plain words. */
export function graphIssues(graph: Graph, library: Library): GraphIssue[] {
  const issues: GraphIssue[] = [];
  if (!runOrder(graph)) issues.push({ message: "The wires make a loop." });
  if (!graph.nodes.length) issues.push({ message: "Add a step from the library." });
  for (const input of graph.inputs) {
    const both = "reading" in input && "readings" in input;
    const readings = "readings" in input ? input.readings : "reading" in input ? [input.reading] : [];
    if (both || !readings.length) issues.push({ node: input.id, message: "Name one reading or a list of readings." });
    else if (readings.some(reading => !reading.source || !reading.entity || !reading.field)) {
      issues.push({ node: input.id, message: "Name the source, entity and field of every reading." });
    }
  }
  for (const wire of graph.wires) {
    const outlet = outletPort(graph, library, wire.from);
    const inlet = inletPort(graph, library, wire.to);
    const node = splitRef(wire.to).node;
    if (!outlet || !inlet) issues.push({ node, message: `The wire from ${wire.from} to ${wire.to} does not join two known ports.` });
    else if (!fits(outlet.type, inlet.type)) {
      issues.push({ node, message: `${inlet.name} takes ${typeName(inlet.type, 2)}, but its wire carries ${typeName(outlet.type, 2)}.` });
    }
  }
  const { problems } = widths(graph, library);
  for (const node of graph.nodes) {
    const entry = library.get(node.component);
    if (!entry) {
      issues.push({ node: node.id, message: `The library has no component ${node.component}.` });
      continue;
    }
    if (entry.digest !== node.digest) issues.push({ node: node.id, message: `This is not the build of ${node.component} the library holds.` });
    for (const port of entry.card.inputs) {
      const count = graph.wires.filter(wire => wire.to === portRef(node.id, port.name)).length;
      if (count === 0) issues.push({ node: node.id, message: `Connect ${port.name}: every input needs a wire.` });
      if (count > 1) issues.push({ node: node.id, message: `${port.name} has ${count} wires; an input takes one.` });
    }
    for (const spec of entry.card.settings) {
      const issue = settingIssue(spec, node.settings[spec.name]);
      if (issue) issues.push({ node: node.id, message: `${spec.name}: ${issue}` });
    }
    for (const message of problems.get(node.id) ?? []) issues.push({ node: node.id, message });
  }
  return issues;
}

/** Keys sorted at every level and no whitespace: the form a graph's digest is taken of. */
function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    const entries = Object.entries(value).filter(([, item]) => item !== undefined).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonicalJson(item)}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

export async function graphDigest(graph: Graph): Promise<string> {
  const bytes = new TextEncoder().encode(canonicalJson(graph));
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return `sha256:${[...hash].map(byte => byte.toString(16).padStart(2, "0")).join("")}`;
}

/** Parse a graph file, refusing anything that is not in the graph format. */
export function parseGraph(text: string): Graph {
  const value: unknown = JSON.parse(text);
  if (!value || typeof value !== "object" || (value as Graph).format !== GRAPH_FORMAT) {
    throw new Error(`This file is not a graph in the ${GRAPH_FORMAT} format.`);
  }
  const graph = value as Graph;
  if (!Array.isArray(graph.inputs) || !Array.isArray(graph.nodes) || !Array.isArray(graph.wires)) {
    throw new Error("This graph is missing its inputs, nodes or wires.");
  }
  const ids = [...graph.inputs.map(input => input.id), ...graph.nodes.map(node => node.id)];
  if (new Set(ids).size !== ids.length) throw new Error("Two inputs or nodes in this graph share an id.");
  if (ids.some(id => !/^[A-Za-z0-9_-]+$/.test(id))) throw new Error("An id in this graph uses something other than letters, digits, _ and -.");
  return graph;
}
