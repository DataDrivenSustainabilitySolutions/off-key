import { describe, expect, it } from "vitest";
import {
  addNode, connect, fits, graphDigest, graphIssues, libraryOf, parseGraph, removeItem, shapeLabel, widths, wireIssue,
  type Graph, type LibraryEntry,
} from "@/features/composer/graph";
import libraryText from "@/features/composer/fixtures/library.json?raw";
import graphText from "@/features/composer/fixtures/oven.graph.json?raw";
import recordingText from "@/features/composer/fixtures/oven.recording.jsonl?raw";
import { anyFirings, firings, fullValue, parseRecording, shortValue } from "@/features/composer/recording";

const entries = JSON.parse(libraryText) as LibraryEntry[];
const library = libraryOf(entries);
const oven = parseGraph(graphText);
const entry = (name: string) => entries.find(item => item.component.startsWith(`${name}@`))!;

describe("which port types fit", () => {
  it("joins the same type, and a value into features, and nothing else", () => {
    expect(fits("score", "score")).toBe(true);
    expect(fits("value", "features")).toBe(true);
    expect(fits("features", "value")).toBe(false);
    expect(fits("score", "p-value")).toBe(false);
    expect(fits("event", "score")).toBe(false);
  });

  it("refuses a score into a features port, and a wire that closes a loop", () => {
    expect(wireIssue(oven, library, "strange.score", "spike.x")).toBe("This port takes features, not scores.");
    expect(wireIssue(oven, library, "exhaust", "spike.x")).toBeNull();
    expect(wireIssue(oven, library, "spike.fired", "smooth.x")).toBe("This port takes features, not events.");
    const chain = addNode(oven, entry("rolling-mean"));
    const wired = connect(chain.graph, "smooth.mean", `${chain.id}.x`);
    expect(wireIssue(wired, library, `${chain.id}.mean`, "smooth.x")).toBe("This wire would make a loop.");
  });
});

describe("the shape on each wire", () => {
  it("broadcasts a per-feature step across a wire of three readings", () => {
    const { outlets, instances } = widths(oven, library);
    expect(shapeLabel(outlets.get("zones")!)).toBe("3 features");
    expect(shapeLabel(outlets.get("smooth.mean")!)).toBe("3 features");
    expect(shapeLabel(outlets.get("spike.fired")!)).toBe("3 events");
    expect(shapeLabel(outlets.get("exhaust")!)).toBe("1 value");
    expect(shapeLabel(outlets.get("strange.score")!)).toBe("1 score");
    expect(instances.get("smooth")).toBe(3);
  });

  it("reports two different widths on one node", () => {
    const mean = entry("rolling-mean");
    const two: LibraryEntry = { ...mean, component: "two@0.1.0", card: { ...mean.card,
      inputs: [...mean.card.inputs, { name: "y", description: "", type: "features", shape: "per-feature" }] } };
    const pair: Graph = { ...oven, inputs: [...oven.inputs, { id: "pair", readings: [
      { source: "s", entity: "a", field: "f" }, { source: "s", entity: "b", field: "f" }] }] };
    const { graph, id } = addNode(pair, two);
    const wired = connect(connect(graph, "zones", `${id}.x`), "pair", `${id}.y`);
    expect(widths(wired, libraryOf([...entries, two])).problems.get(id)).toEqual(["Its inputs carry 3 and 2 features; they must match."]);
  });
});

describe("joint ports", () => {
  const mean = entry("rolling-mean");
  const card = (inputs: LibraryEntry["card"]["inputs"], outputs: LibraryEntry["card"]["outputs"]) => ({ ...mean.card, inputs, outputs });
  const port = (name: string, type: LibraryEntry["card"]["inputs"][number]["type"], shape: "joint" | "per-feature") =>
    ({ name, description: "", type, shape });
  const pca: LibraryEntry = { ...mean, component: "pca@0.1.0", card: card([port("x", "features", "joint")], [port("y", "features", "joint")]) };
  const forest: LibraryEntry = { ...mean, component: "forest@0.1.0", card: card([port("x", "features", "per-feature")], [port("score", "score", "joint")]) };
  const calibrate: LibraryEntry = { ...mean, component: "calibrate@0.1.0", card: card([port("s", "score", "joint")], [port("p", "p-value", "joint")]) };
  const lib = libraryOf([...entries, pca, forest, calibrate]);

  it("gives a joint features output an unknown length that only a joint port may take", () => {
    const { graph, id } = addNode(oven, pca);
    const wired = connect(graph, "zones", `${id}.x`);
    expect(shapeLabel(widths(wired, lib).outlets.get(`${id}.y`)!)).toBe("features of any length");
    const next = addNode(wired, mean);
    expect(wireIssue(next.graph, lib, `${id}.y`, `${next.id}.x`))
      .toBe("x reads a vector of unknown length; only a joint port can take it.");
    const joint = addNode(wired, pca);
    expect(wireIssue(joint.graph, lib, `${id}.y`, `${joint.id}.x`)).toBeNull();
  });

  it("refuses to broadcast a node with one joint score, and a wide wire into a joint score port", () => {
    const { graph, id } = addNode(oven, forest);
    expect(wireIssue(graph, lib, "zones", `${id}.x`)).toBe("It runs once per feature, so it cannot give one score on score.");
    expect(wireIssue(graph, lib, "exhaust", `${id}.x`)).toBeNull();
    const next = addNode(oven, calibrate);
    const strange = addNode(next.graph, { ...entry("mad-score") });
    const wired = connect(strange.graph, "zones", `${strange.id}.x`);
    expect(wireIssue(wired, lib, `${strange.id}.score`, `${next.id}.s`)).toBe("s takes one score, but its wire carries 3.");
    expect(wireIssue(wired, lib, "strange.score", `${next.id}.s`)).toBeNull();
  });
});

describe("what keeps a graph from running", () => {
  it("finds nothing in the example", () => {
    expect(graphIssues(oven, library)).toEqual([]);
  });

  it("names an input without a wire and a setting out of range", () => {
    const { graph, id } = addNode(oven, entry("zscore-rule"));
    const tuned = { ...graph, nodes: graph.nodes.map(node => node.id === id ? { ...node, settings: { ...node.settings, size: 1 } } : node) };
    expect(graphIssues(tuned, library).map(issue => issue.message)).toEqual([
      "Connect x: every input needs a wire.",
      "size: Give a number from 2 to 100000.",
    ]);
  });

  it("names a wire whose types no longer fit, a port with two wires and a blank reading", () => {
    const widened: Graph = { ...oven, inputs: oven.inputs.map(input => input.id === "exhaust"
      ? { id: "exhaust", readings: [{ source: "oven-1", entity: "exhaust", field: "" }] } : input),
    wires: [...oven.wires, { from: "zones", to: "spike.x" }] };
    expect(graphIssues(widened, library).map(issue => issue.message)).toEqual([
      "Name the source, entity and field of every reading.",
      "x has 2 wires; an input takes one.",
    ]);
    const scored: Graph = { ...oven, wires: [...oven.wires.filter(wire => wire.to !== "spike.x"), { from: "strange.score", to: "spike.x" }] };
    expect(graphIssues(scored, library).map(issue => issue.message)).toEqual(["x takes features, but its wire carries scores."]);
  });

  it("drops every wire of a removed node", () => {
    const without = removeItem(oven, "smooth");
    expect(without.wires.map(wire => `${wire.from}->${wire.to}`)).toEqual(["exhaust->drift.x", "exhaust->strange.x"]);
    expect(graphIssues(without, library).map(issue => issue.message)).toEqual(["Connect x: every input needs a wire."]);
  });
});

it("takes the graph's digest as the recording that was made for it names it", async () => {
  const header = JSON.parse(recordingText.slice(0, recordingText.indexOf("\n"))) as { graph: string };
  expect(await graphDigest(oven)).toBe(header.graph);
});

describe("the replay recording", () => {
  const recording = parseRecording(recordingText);

  it("has a value or null for every output port and input of its graph, at every tick", () => {
    const keys = [...oven.inputs.map(input => input.id), ...oven.nodes.flatMap(node =>
      library.get(node.component)!.card.outputs.map(port => `${node.id}.${port.name}`))].sort();
    expect(recording.ticks).toHaveLength(recording.header.ticks);
    for (const tick of recording.ticks) expect(Object.keys(tick.ports).sort()).toEqual(keys);
  });

  it("finds where each port fired, and words values short and in full", () => {
    expect(firings(recording, "spike.fired").slice(0, 3)).toEqual([555, 632, 700]);
    expect(anyFirings(recording)[0]).toBe(555);
    const spike = recording.ticks[555]!.ports["spike.fired"];
    expect(shortValue(spike)).toBe("– · fired · –");
    expect(fullValue(spike)[1]).toMatch(/^Feature 2: fired, x = 183.857 is 4.96 standard deviations/);
    expect(shortValue(recording.ticks[0]!.ports.zones)).toBe("179.6 · 184.1 · 188.3");
    expect(fullValue(null)).toEqual(["Nothing this tick"]);
  });

  it("refuses a file in another format, and a recording cut short", () => {
    expect(() => parseRecording('{"format": "other"}')).toThrow("not a recording");
    const cut = recordingText.split("\n").slice(0, 10).join("\n");
    expect(() => parseRecording(cut)).toThrow("should have 1000 ticks but has 9");
  });

  it("ends at a failure, even on its first tick", () => {
    const lines = recordingText.split("\n");
    const failure = JSON.stringify({ failure: { node: "spike", instance: 1, tick: 2, time: 1, reason: "boom" } });
    expect(parseRecording(`${lines.slice(0, 3).join("\n")}\n${failure}\n`).failure?.node).toBe("spike");
    expect(parseRecording(`${lines[0]}\n${failure}\n`).ticks).toEqual([]);
    expect(() => parseRecording(`${lines[0]}\n${failure}\n${lines[1]}\n`)).toThrow("goes on after a failure");
  });

  it("names the line at fault", () => {
    const lines = recordingText.split("\n");
    expect(() => parseRecording(`${lines[0]}\n${lines[1]}\n{not json\n`)).toThrow("Line 3 of this recording is not JSON.");
    expect(() => parseRecording(`${lines[0]}\n{"time": "soon"}\n`)).toThrow("Line 2 of this recording is not a tick.");
    expect(() => parseRecording('{"format": "aberration.recording/1"}')).toThrow("lacks its graph, host, from, to, ticks or every");
    expect(() => parseRecording(lines[0]!)).toThrow("should have 1000 ticks but has 0");
  });
});
