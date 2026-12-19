/**
 * Replays a graph in the browser: each component's WebAssembly, transpiled by jco, runs once per
 * feature it broadcasts over, node after node in run order, and every port is recorded in the
 * `aberration.recording/1` format. The browser gives no fuel budget or memory cap, so callers run
 * this in a worker they can stop. It takes no snapshots, so its recordings have `every` 0.
 */
import { graphDigest, portRef, runOrder, widths, type Graph, type Library, type LibraryEntry } from "./graph";
import type { Recording } from "./recording";

type WitValue =
  | { tag: "number"; val: number }
  | { tag: "vector"; val: Float64Array | number[] }
  | { tag: "event"; val: { reason: string; strength: number } }
  | { tag: "alarm"; val: { event: { reason: string; strength: number }; evidenceFrom: bigint; evidenceTo: bigint } };
type WitSetting = { name: string; value: { tag: string; val: bigint | number | boolean | string } };
type Instance = { step(tick: { time: bigint; inputs: (WitValue | undefined)[] }): (WitValue | undefined)[] };

/** What a component's jco bindings export: `init` builds an instance from its settings. */
export type Runtime = { init(settings: WitSetting[]): Instance };
/** Gives a fresh instantiation of a component each call, as the host gives each instance its own store. */
export type LoadRuntime = (entry: LibraryEntry) => Promise<Runtime>;

type Single = number | { reason: string; strength: number } | { reason: string; strength: number; evidence_from: number; evidence_to: number } | null;
type Value = Single | Single[];

/** The readings at each tick, keyed by graph input as a recording keys them. */
export type ReadingTicks = { time: number; ports: Record<string, Value> }[];

const finite = (value: number) => Number.isFinite(value) ? value : undefined;

function toWit(value: Single | undefined): WitValue | undefined {
  if (value === null || value === undefined) return undefined;
  if (typeof value === "number") return finite(value) === undefined ? undefined : { tag: "number", val: value };
  if ("evidence_from" in value) return { tag: "alarm", val: { event: { reason: value.reason, strength: value.strength },
    evidenceFrom: BigInt(value.evidence_from), evidenceTo: BigInt(value.evidence_to) } };
  return { tag: "event", val: { reason: value.reason, strength: value.strength } };
}

function fromWit(value: WitValue | undefined): Value {
  if (!value) return null;
  switch (value.tag) {
    case "number": return value.val;
    case "vector": return [...value.val];
    case "event": return { reason: value.val.reason, strength: value.val.strength };
    case "alarm": return { reason: value.val.event.reason, strength: value.val.event.strength,
      evidence_from: Number(value.val.evidenceFrom), evidence_to: Number(value.val.evidenceTo) };
  }
}

function witSettings(entry: LibraryEntry, given: Graph["nodes"][number]["settings"]): WitSetting[] {
  return entry.card.settings.filter(spec => given[spec.name] !== undefined).map(spec => {
    const value = given[spec.name]!;
    const kind = spec.kind;
    if ("integer" in kind) return { name: spec.name, value: { tag: "integer", val: BigInt(value as number) } };
    if ("number" in kind) return { name: spec.name, value: { tag: "number", val: value as number } };
    if ("boolean" in kind) return { name: spec.name, value: { tag: "boolean", val: value as boolean } };
    return { name: spec.name, value: { tag: "choice", val: String(value) } };
  });
}

/** Whatever a component threw, worded as the host words it: its own failure, or how it stopped. */
function reasonOf(error: unknown): string {
  const payload = (error as { payload?: { message?: unknown; reason?: unknown } } | undefined)?.payload;
  if (payload && typeof payload.message === "string") return `${payload.message} (${String(payload.reason)})`;
  return `the component stopped: ${error instanceof Error ? error.message : String(error)}`;
}

/** A fresh instance of the step, or why it could not start. */
async function start(entry: LibraryEntry, load: LoadRuntime, settings: WitSetting[]): Promise<Instance | string> {
  const runtime = await load(entry);
  try {
    return runtime.init(settings);
  } catch (error) {
    return reasonOf(error);
  }
}

export async function replayGraph(graph: Graph, library: Library, load: LoadRuntime, readings: ReadingTicks): Promise<Recording> {
  const order = runOrder(graph);
  if (!order) throw new Error("The wires make a loop.");
  const { outlets, instances } = widths(graph, library);
  const nodes = await Promise.all(order.map(async id => {
    const node = graph.nodes.find(item => item.id === id)!;
    const entry = library.get(node.component);
    if (!entry) throw new Error(`The library has no component ${node.component}.`);
    const count = instances.get(id) ?? 1;
    const settings = witSettings(entry, node.settings);
    const wires = entry.card.inputs.map(port => graph.wires.find(wire => wire.to === portRef(id, port.name)));
    const started = await Promise.all(Array.from({ length: count }, () => start(entry, load, settings)));
    const refused = started.find(item => typeof item === "string");
    if (refused !== undefined) throw new Error(`The step ${id} could not start: ${refused}. Change its settings and replay again.`);
    const running = started as Instance[];
    return { id, entry, count, wires, running };
  }));
  const ticks: Recording["ticks"] = [];
  let failure: Recording["failure"];
  run: for (const [index, reading] of readings.entries()) {
    const ports: Record<string, Value> = {};
    for (const input of graph.inputs) ports[input.id] = reading.ports[input.id] ?? null;
    for (const node of nodes) {
      const outputs = node.entry.card.outputs.map(() => [] as Value[]);
      for (let instance = 0; instance < node.count; instance += 1) {
        const inputs = node.entry.card.inputs.map((port, at) => {
          const from = node.wires[at]?.from;
          const value = from === undefined ? null : ports[from] ?? null;
          const width = from === undefined ? 1 : outlets.get(from)?.width;
          if (port.shape === "per-feature") return toWit(Array.isArray(value) ? value[width === 1 ? 0 : instance] : value);
          if (port.type === "features") {
            const vector = Array.isArray(value) ? value : [value];
            return vector.every(item => typeof item === "number" && finite(item) !== undefined)
              ? { tag: "vector" as const, val: Float64Array.from(vector as number[]) } : undefined;
          }
          return toWit(Array.isArray(value) ? value[0] : value);
        });
        const fail = (reason: string) => ({ node: node.id, instance, tick: index, time: reading.time, reason });
        let given: (WitValue | undefined)[];
        try {
          given = node.running[instance]!.step({ time: BigInt(reading.time), inputs });
        } catch (error) {
          failure = fail(reasonOf(error));
          break run;
        }
        if (given.length !== outputs.length) {
          failure = fail(`the component gave ${given.length} outputs; its card has ${outputs.length} output ports`);
          break run;
        }
        given.forEach((value, at) => outputs[at]!.push(fromWit(value)));
      }
      node.entry.card.outputs.forEach((port, at) => {
        const each = outputs[at]!;
        ports[portRef(node.id, port.name)] = node.count > 1 ? each as Single[] : each[0] ?? null;
      });
    }
    ticks.push({ time: reading.time, ports });
  }
  const times = readings.map(item => item.time);
  return {
    header: {
      format: "aberration.recording/1", graph: await graphDigest(graph), host: "browser", ticks: readings.length, every: 0,
      from: times[0] ?? 0, to: times[times.length - 1] ?? 0,
    },
    ticks,
    failure,
  };
}

/** The readings a recording carries for its graph's inputs, to replay a changed graph on the same data. */
export function readingsOf(recording: Recording, graph: Graph): ReadingTicks | undefined {
  const first = recording.ticks[0];
  if (!first || !graph.inputs.every(input => input.id in first.ports)) return undefined;
  const width = (value: unknown) => Array.isArray(value) ? value.length : 1;
  const { outlets } = widths(graph, new Map());
  if (!graph.inputs.every(input => width(first.ports[input.id]) === outlets.get(input.id)?.width)) return undefined;
  return recording.ticks.map(tick => ({
    time: tick.time,
    ports: Object.fromEntries(graph.inputs.map(input => [input.id, tick.ports[input.id] as Value])),
  }));
}
