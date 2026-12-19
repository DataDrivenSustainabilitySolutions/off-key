/// <reference lib="webworker" />
import { replayGraph, type ReadingTicks, type Runtime } from "./browserReplay";
import { libraryOf, type Graph, type LibraryEntry } from "./graph";
import type { Recording } from "./recording";
import manifest from "./builds/manifest.json";

type Bindings = { instantiate: (core: (path: string) => Promise<WebAssembly.Module>, imports: object) => Promise<{ runtime: Runtime }> };
type Build = { bindings: Bindings; modules: Map<string, WebAssembly.Module> };
export type ReplayRequest = { graph: Graph; entries: LibraryEntry[]; readings: ReadingTicks };
/** The worker first says its components are loaded, then gives the replay or what kept it from running. */
export type ReplayReply = { loaded: true } | { recording: Recording; ms: number } | { error: string };

const BINDINGS = import.meta.glob<Bindings>("./builds/*/*.js");
const MODULES = import.meta.glob<string>("./builds/*/*.wasm", { query: "?url", import: "default", eager: true });
const BUILDS = manifest as Record<string, { digest: string; module: string }>;

async function build(entry: LibraryEntry): Promise<Build> {
  const found = BUILDS[entry.component];
  if (!found || found.digest !== entry.digest) {
    throw new Error(`This browser has no build of ${entry.component} as the library describes it. Regenerate the builds with fixtures/composer.py.`);
  }
  const dir = `./builds/${entry.component}/`;
  try {
    const bindings = await BINDINGS[`${dir}${found.module}`]!();
    const modules = new Map<string, WebAssembly.Module>();
    for (const [path, url] of Object.entries(MODULES)) {
      if (!path.startsWith(dir)) continue;
      const response = await fetch(url);
      if (!response.ok) throw new Error(response.statusText);
      modules.set(path.slice(dir.length), await WebAssembly.compile(await response.arrayBuffer()));
    }
    return { bindings, modules };
  } catch {
    throw new Error(`This browser could not load ${entry.component}. Reload the page and replay again.`);
  }
}

/** Runs a replay off the page, so a component that never returns can be stopped with the worker. */
self.onmessage = async (event: MessageEvent<ReplayRequest>) => {
  const { graph, entries, readings } = event.data;
  const reply = (message: ReplayReply) => self.postMessage(message);
  try {
    const library = libraryOf(entries);
    const builds = new Map<string, Build>();
    for (const node of graph.nodes) {
      const entry = library.get(node.component);
      if (entry && !builds.has(entry.component)) builds.set(entry.component, await build(entry));
    }
    reply({ loaded: true });
    const started = performance.now();
    const recording = await replayGraph(graph, library, async entry => {
      const { bindings, modules } = builds.get(entry.component)!;
      const { runtime } = await bindings.instantiate(async path => modules.get(path)!, {});
      return runtime;
    }, readings);
    reply({ recording, ms: performance.now() - started });
  } catch (error) {
    reply({ error: error instanceof Error ? error.message : String(error) });
  }
};
