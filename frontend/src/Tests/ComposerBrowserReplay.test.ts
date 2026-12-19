// @vitest-environment node
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { describe, expect, it } from "vitest";
import { readingsOf, replayGraph, type LoadRuntime, type Runtime } from "@/features/composer/browserReplay";
import { anyFirings, type Recording } from "@/features/composer/recording";
import { libraryOf, parseGraph, type LibraryEntry } from "@/features/composer/graph";
import { parseRecording } from "@/features/composer/recording";
import libraryText from "@/features/composer/fixtures/library.json?raw";
import graphText from "@/features/composer/fixtures/oven.graph.json?raw";
import recordingText from "@/features/composer/fixtures/oven.recording.jsonl?raw";

const BUILDS = join(__dirname, "..", "features", "composer", "builds");
const manifest = JSON.parse(readFileSync(join(BUILDS, "manifest.json"), "utf8")) as Record<string, { digest: string; module: string }>;
const library = libraryOf(JSON.parse(libraryText) as LibraryEntry[]);
const oven = parseGraph(graphText);
const recorded = parseRecording(recordingText);

/** The same jco bindings the browser loads, read from disk. */
const load: LoadRuntime = async entry => {
  const dir = join(BUILDS, entry.component);
  const bindings = await import(/* @vite-ignore */ pathToFileURL(join(dir, manifest[entry.component]!.module)).href) as {
    instantiate: (core: (path: string) => Promise<WebAssembly.Module>, imports: object) => Promise<{ runtime: Runtime }>;
  };
  const { runtime } = await bindings.instantiate(path => WebAssembly.compile(readFileSync(join(dir, path))), {});
  return runtime;
};

describe("replaying a graph through the browser bindings", () => {
  it("serves the same builds the library names", () => {
    for (const entry of library.values()) expect(manifest[entry.component]?.digest).toBe(entry.digest);
  });

  it("gives every port the value the server's host gave, to the bit", async () => {
    const readings = readingsOf(recorded, oven)!;
    const replayed = await replayGraph(oven, library, load, readings);
    expect(replayed.failure).toBeUndefined();
    expect(replayed.header.graph).toBe(recorded.header.graph);
    expect(replayed.ticks).toHaveLength(recorded.ticks.length);
    replayed.ticks.forEach((tick, index) => expect(tick).toStrictEqual(recorded.ticks[index]));
  }, 60_000);

  it("replays a changed graph on the same readings", async () => {
    const tuned = { ...oven, nodes: oven.nodes.map(node => node.id === "spike" ? { ...node, settings: { ...node.settings, threshold: 5 } } : node) };
    const replayed = await replayGraph(tuned, library, load, readingsOf(recorded, oven)!);
    expect(replayed.failure).toBeUndefined();
    expect(replayed.header.graph).not.toBe(recorded.header.graph);
    expect(anyFirings(recorded)).toHaveLength(45);
    expect(anyFirings(replayed)).toHaveLength(38);
  }, 60_000);

  it("only takes readings whose inputs match the graph's", () => {
    expect(readingsOf(recorded, { ...oven, inputs: [{ id: "zones", reading: { source: "s", entity: "e", field: "f" } }, oven.inputs[1]!] }))
      .toBeUndefined();
  });
});

/** Components that pass nothing on, except where a test makes one fail. */
function fake(fail: { component: string; instance: number; tick?: number; outputs?: number; init?: boolean }) {
  const made = new Map<string, number>();
  const loads = new Map<string, number>();
  const load: LoadRuntime = async entry => {
    loads.set(entry.component, (loads.get(entry.component) ?? 0) + 1);
    return {
      init() {
        const instance = made.get(entry.component) ?? 0;
        made.set(entry.component, instance + 1);
        const failing = entry.component === fail.component && instance === fail.instance;
        if (failing && fail.init) throw Object.assign(new Error("[object Object]"), { payload: { message: "size must be odd", reason: "settings" } });
        let tick = 0;
        return {
          step() {
            const count = failing && fail.outputs !== undefined && tick === fail.tick ? fail.outputs : entry.card.outputs.length;
            if (failing && fail.outputs === undefined && tick === fail.tick) throw new Error("unreachable");
            tick += 1;
            return Array.from({ length: count }, () => undefined);
          },
        };
      },
    };
  };
  return { load, loads };
}

describe("a replay that stops", () => {
  const readings = readingsOf(recorded, oven)!.slice(0, 10);
  const smooth = oven.nodes.find(node => node.id === "smooth")!.component;
  const cut = (replayed: Recording) => [replayed.ticks.length, replayed.failure];

  it("gives each broadcast instance its own instantiation", async () => {
    const { load, loads } = fake({ component: "", instance: 0 });
    await replayGraph(oven, library, load, readings);
    expect(loads.get(smooth)).toBe(3);
  });

  it("ends at the tick where an instance stopped, worded as the host words it", async () => {
    const { load } = fake({ component: smooth, instance: 1, tick: 4 });
    expect(cut(await replayGraph(oven, library, load, readings)))
      .toStrictEqual([4, { node: "smooth", instance: 1, tick: 4, time: readings[4]!.time, reason: "the component stopped: unreachable" }]);
  });

  it("ends where a step gives the wrong number of outputs", async () => {
    const { load } = fake({ component: smooth, instance: 2, tick: 0, outputs: 0 });
    expect(cut(await replayGraph(oven, library, load, readings))).toStrictEqual([0, {
      node: "smooth", instance: 2, tick: 0, time: readings[0]!.time, reason: "the component gave 0 outputs; its card has 1 output ports",
    }]);
  });

  it("says which step could not start and why", async () => {
    const { load } = fake({ component: smooth, instance: 0, init: true });
    await expect(replayGraph(oven, library, load, readings))
      .rejects.toThrow("The step smooth could not start: size must be odd (settings). Change its settings and replay again.");
  });
});

describe("readings for a replay", () => {
  it("refuses a recording whose times are not whole milliseconds", () => {
    const [header, first] = recordingText.split("\n");
    expect(() => parseRecording([header!.replace(/"ticks":\d+/, '"ticks":1'), first!.replace(/"time":(\d+)/, '"time":$1.5')].join("\n")))
      .toThrow("Line 2 of this recording has a time that is not a whole number of milliseconds.");
  });
});
