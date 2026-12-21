import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getErrorMessage } from "@/lib/errors";
import type { SavedGraphSummary } from "@/types/api.generated";
import { CardView } from "./CardView";
import { ComponentLibrary } from "./ComponentLibrary";
import { ComposerCanvas } from "./ComposerCanvas";
import { NodePanel } from "./NodePanel";
import { ReplayScrubber } from "./ReplayScrubber";
import { StartMonitorPanel } from "./StartMonitorPanel";
import { composerApi, mergeLibraryEntries } from "./api";
import { readingsOf, type ReadingTicks } from "./browserReplay";
import type { ReplayReply, ReplayRequest } from "./replayWorker";
import { anyFirings, parseRecording, type Recording } from "./recording";
import { addNode, GRAPH_FORMAT, graphDigest, graphIssues, libraryOf, parseGraph, removeItem, type Graph, type LibraryEntry } from "./graph";
import { placeAll, placeNew, type Positions } from "./layout";
import libraryText from "./fixtures/library.json?raw";
import exampleText from "./fixtures/oven.graph.json?raw";
import "./composer.css";

const ENTRIES = JSON.parse(libraryText) as LibraryEntry[];
/** A replay in the browser has no fuel budget, so one that runs longer than this is stopped. */
const BROWSER_LIMIT_MS = 30_000;
const loadExample = () => import("./fixtures/oven.recording.jsonl?raw").then(module => parseRecording(module.default));
const EXAMPLE = parseGraph(exampleText);
const EXAMPLE_INPUTS = EXAMPLE.inputs
  .map(input => "readings" in input ? `${input.id} (${input.readings.length} readings)` : input.id).join(" and ");
const sameInputs = (a: Graph["inputs"], b: Graph["inputs"]) => JSON.stringify(a) === JSON.stringify(b);
type Readings = { inputs: Graph["inputs"]; ticks: ReadingTicks };

const emptyGraph = (): Graph => ({
  format: GRAPH_FORMAT, title: "New graph",
  inputs: [{ id: "reading", reading: { source: "", entity: "", field: "" } }], nodes: [], wires: [],
});

function download(graph: Graph) {
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(graph, null, 2)}\n`], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${graph.title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "graph"}.graph.json`;
  link.click();
  URL.revokeObjectURL(url);
}

/**
 * The graph composer: any component from the library, wired wherever the ports' types fit.
 * It edits a graph in the `aberration.graph/1` format, replays it in the browser, and starts live or shadow monitors.
 */
export function GraphComposer() {
  const [liveEntries, setLiveEntries] = useState<LibraryEntry[]>([]);
  const entries = useMemo(() => mergeLibraryEntries(ENTRIES, liveEntries), [liveEntries]);
  const library = useMemo(() => libraryOf(entries), [entries]);
  const [graph, setGraph] = useState<Graph>(EXAMPLE);
  const [positions, setPositions] = useState<Positions>(() => placeAll(EXAMPLE));
  const [savedGraphs, setSavedGraphs] = useState<SavedGraphSummary[]>([]);
  const [savedId, setSavedId] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [chosen, setSelected] = useState<string>();
  const [preview, setPreview] = useState<string>();
  const [startingMonitor, setStartingMonitor] = useState(false);
  const [error, setError] = useState("");
  const [canvasKey, setCanvasKey] = useState(0);
  const [recording, setRecording] = useState<Recording>();
  const [tick, setTick] = useState(0);
  const [digest, setDigest] = useState<string>();
  const [caption, setCaption] = useState<string>();
  const [running, setRunning] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const opened = useRef(0);
  const worker = useRef<Worker>(undefined);
  const readings = useRef<Readings>(undefined);
  const recordingFile = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    void composerApi.loadLiveLibraryEntries({ signal: controller.signal })
      .then(loaded => { if (!controller.signal.aborted) setLiveEntries(loaded); })
      .catch(() => { /* Fall back to the built-in component library when the API is unavailable. */ });
    void composerApi.listSavedGraphs({ signal: controller.signal })
      .then(loaded => { if (!controller.signal.aborted) setSavedGraphs(loaded); })
      .catch(() => { /* Saved graphs require an authenticated backend session. */ });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    let current = true;
    void graphDigest(graph).then(value => { if (current) setDigest(value); });
    return () => { current = false; };
  }, [graph]);
  const events = useMemo(() => recording ? anyFirings(recording) : [], [recording]);
  const values = recording?.ticks[Math.min(tick, recording.ticks.length - 1)]?.ports;
  const showRecording = useCallback((next: Recording, made?: string) => {
    setRecording(next);
    setCaption(made);
    setError("");
    setTick(anyFirings(next)[0] ?? 0);
  }, []);
  const notice = recording && digest && recording.header.graph !== digest
    ? "This recording was made for another version of this graph. Ports it does not know show no value." : undefined;
  const issues = useMemo(() => graphIssues(graph, library), [graph, library]);
  const selected = chosen && [...graph.inputs, ...graph.nodes].some(item => item.id === chosen) ? chosen : undefined;

  const stopReplay = useCallback(() => {
    opened.current += 1;
    worker.current?.terminate();
    worker.current = undefined;
    setRunning(false);
  }, []);
  useEffect(() => stopReplay, [stopReplay]);
  /** Shows a recorded replay and keeps its readings, so the graph can be replayed on them after an edit. */
  const openRecording = (next: Recording, inputs: Graph["inputs"]) => {
    const ticks = readingsOf(next, { ...graph, inputs, nodes: [], wires: [] });
    readings.current = ticks && !next.failure ? { inputs, ticks } : undefined;
    showRecording(next);
  };
  const open = (next: Graph, customPositions?: Positions, loadedId?: string) => {
    stopReplay();
    readings.current = undefined;
    setGraph(next);
    setPositions(customPositions && Object.keys(customPositions).length > 0 ? customPositions : placeAll(next));
    setSavedId(loadedId);
    setSelected(undefined); setPreview(undefined); setError(""); setRecording(undefined);
    setCanvasKey(key => key + 1);
  };
  const saveToServer = async () => {
    setSaving(true);
    setError("");
    try {
      const name = graph.title.trim() || "Untitled graph";
      const saved = savedId
        ? await composerApi.updateSavedGraph(savedId, {
          name,
          graph: graph as unknown as Record<string, unknown>,
          layout: positions as unknown as Record<string, unknown>,
        })
        : await composerApi.createSavedGraph({
          name,
          graph: graph as unknown as Record<string, unknown>,
          layout: positions as unknown as Record<string, unknown>,
        });
      setSavedId(saved.id);
      setSavedGraphs(previous => [
        saved,
        ...previous.filter(item => item.id !== saved.id),
      ]);
    } catch (reason) {
      setError(getErrorMessage(reason));
    } finally {
      setSaving(false);
    }
  };
  const openSaved = async (id: string) => {
    if (!id) return;
    setError("");
    try {
      const loaded = await composerApi.getSavedGraph(id);
      const parsed = parseGraph(JSON.stringify(loaded.graph));
      open(parsed, loaded.layout as Positions | undefined, loaded.id);
    } catch (reason) {
      setError(getErrorMessage(reason));
    }
  };
  const deleteSaved = async () => {
    if (!savedId) return;
    setError("");
    try {
      const target = savedId;
      await composerApi.deleteSavedGraph(target);
      setSavedGraphs(previous => previous.filter(item => item.id !== target));
      setSavedId(undefined);
    } catch (reason) {
      setError(getErrorMessage(reason));
    }
  };
  /** Runs this graph on the readings of the open recording, or of the example, in a worker in this browser. */
  const replayHere = async () => {
    stopReplay();
    const request = opened.current;
    setRunning(true);
    setError("");
    try {
      const kept = readings.current && sameInputs(readings.current.inputs, graph.inputs) ? readings.current.ticks : undefined;
      const ticks = kept ?? (sameInputs(EXAMPLE.inputs, graph.inputs) ? readingsOf(await loadExample(), EXAMPLE) : undefined);
      if (!ticks) {
        throw new Error(`There are no recorded readings for this graph's inputs. Open a recording of them first, or use the example's inputs: ${EXAMPLE_INPUTS}.`);
      }
      const running = new Worker(new URL("./replayWorker.ts", import.meta.url), { type: "module" });
      worker.current = running;
      const result = await new Promise<Exclude<ReplayReply, { loaded: true }>>(resolve => {
        let timer: number | undefined;
        const stop = (error: string) => () => { window.clearTimeout(timer); resolve({ error }); };
        running.onmessage = (event: MessageEvent<ReplayReply>) => {
          if ("loaded" in event.data) {
            timer = window.setTimeout(stop(`The replay ran longer than ${BROWSER_LIMIT_MS / 1000} seconds and was stopped. `
              + "A step may be stuck: check its settings, or replay a smaller graph."), BROWSER_LIMIT_MS);
          } else {
            window.clearTimeout(timer);
            resolve(event.data);
          }
        };
        running.onerror = stop("The replay could not start in this browser. Reload the page and replay again.");
        running.onmessageerror = stop("The replay's result could not be read. Reload the page and replay again.");
        const message: ReplayRequest = { graph, entries, readings: ticks };
        running.postMessage(message);
      });
      if (opened.current !== request) return;
      if ("error" in result) throw new Error(result.error);
      showRecording(result.recording, `Replayed in this browser in ${Math.round(result.ms)} ms, on the recorded readings.`);
    } catch (reason) {
      if (opened.current === request) setError(getErrorMessage(reason));
    } finally {
      if (opened.current === request) stopReplay();
    }
  };
  const remove = (id: string) => { setGraph(removeItem(graph, id)); setSelected(undefined); };
  const add = (entry: LibraryEntry) => {
    const { graph: next, id } = addNode(graph, entry);
    setGraph(next); setPositions({ ...positions, [id]: placeNew(positions) }); setSelected(id); setPreview(undefined); setStartingMonitor(false);
  };
  const addInput = () => {
    const taken = new Set([...graph.inputs.map(input => input.id), ...graph.nodes.map(node => node.id)]);
    let id = "reading";
    for (let n = 2; taken.has(id); n += 1) id = `reading-${n}`;
    setGraph({ ...graph, inputs: [...graph.inputs, { id, reading: { source: "", entity: "", field: "" } }] });
    setPositions({ ...positions, [id]: placeNew(positions, 0) });
    setSelected(id); setPreview(undefined); setStartingMonitor(false);
  };
  const previewed = preview ? library.get(preview) : undefined;
  const hasPanel = Boolean(startingMonitor || previewed || selected);

  return <section className="cp-composer" aria-label="Graph composer">
    <header className="cp-toolbar">
      <label className="cp-title">Graph title
        <input value={graph.title} onChange={event => setGraph({ ...graph, title: event.target.value })} /></label>
      <div className="cp-toolbar-actions">
        {savedGraphs.length > 0 && <select aria-label="Saved graphs" value={savedId ?? ""}
          onChange={event => void openSaved(event.target.value)}>
          <option value="">Saved graphs ({savedGraphs.length})</option>
          {savedGraphs.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>}
        <button type="button" disabled={saving} onClick={() => void saveToServer()}>
          {saving ? "Saving…" : savedId ? "Save" : "Save graph"}</button>
        {savedId && <button type="button" onClick={() => void deleteSaved()}>Delete saved</button>}
        <button type="button" onClick={() => open(emptyGraph())}>New graph</button>
        <button type="button" onClick={() => open(EXAMPLE)}>Open example</button>
        <button type="button" onClick={() => file.current?.click()}>Open file</button>
        <button type="button" onClick={() => download(graph)}>Save file</button>
        <button type="button" onClick={addInput}>Add reading</button>
        <button type="button" onClick={() => {
          open(EXAMPLE);
          const request = opened.current;
          void loadExample()
            .then(example => { if (opened.current === request) openRecording(example, EXAMPLE.inputs); })
            .catch(reason => setError(getErrorMessage(reason)));
        }}>Replay example</button>
        <button type="button" disabled={running || issues.length > 0}
          title={issues.length ? "Fix what keeps this graph from running first." : undefined} onClick={() => void replayHere()}>
          {running ? "Replaying…" : "Replay in the browser"}</button>
        <button type="button" onClick={() => recordingFile.current?.click()}>Open recording</button>
        {recording && <button type="button" onClick={() => { stopReplay(); setRecording(undefined); }}>Close replay</button>}
        <button type="button" className="is-primary" disabled={issues.length > 0}
          title={issues.length ? "Fix what keeps this graph from running first." : undefined}
          onClick={() => { setStartingMonitor(open => !open); setPreview(undefined); setSelected(undefined); }}>
          Start monitor</button>
        <input ref={recordingFile} type="file" accept=".jsonl,.json" hidden aria-label="Recording file"
          onChange={event => {
            const chosen = event.target.files?.[0];
            event.target.value = "";
            if (!chosen) return;
            stopReplay();
            void chosen.text().then(text => openRecording(parseRecording(text), graph.inputs)).catch(reason => setError(getErrorMessage(reason)));
          }} />
        <input ref={file} type="file" accept=".json,application/json" hidden aria-label="Graph file"
          onChange={event => {
            const chosen = event.target.files?.[0];
            event.target.value = "";
            if (!chosen) return;
            void chosen.text().then(text => open(parseGraph(text))).catch(reason => setError(getErrorMessage(reason)));
          }} />
      </div>
    </header>
    <p className="cp-intro">
      Draw a wire from an output dot to an input dot: wires only join ports whose types fit, and each wire says what it carries.
      Choose a step for its card and settings, replay it here, or start it as a shadow or live monitor.
    </p>
    {error && <p className="cp-error" role="alert">{error}</p>}
    <p className={`cp-status${issues.length ? " has-issues" : ""}`} role="status">
      {issues.length ? `${issues.length} ${issues.length === 1 ? "thing keeps" : "things keep"} this graph from running. Select a step for details.`
        : "This graph is complete: every input has a wire and every setting is in range."}
      {issues.some(issue => !issue.node) && ` ${issues.filter(issue => !issue.node).map(issue => issue.message).join(" ")}`}
    </p>
    {recording && <ReplayScrubber key={`${recording.header.graph}:${recording.header.from}:${canvasKey}`} recording={recording} tick={tick} events={events} onTick={setTick} notice={notice} caption={caption} />}
    <div className={`cp-workspace${hasPanel ? " has-panel" : ""}`}>
      <ComponentLibrary entries={entries} open={preview} onOpen={component => { setPreview(component); setSelected(undefined); setStartingMonitor(false); }} />
      <ComposerCanvas key={canvasKey} graph={graph} library={library} issues={issues} positions={positions} selected={selected} values={values}
        onChange={setGraph} onMove={setPositions} onSelect={id => { setSelected(id); if (id) { setPreview(undefined); setStartingMonitor(false); } }} />
      {hasPanel && <aside className="cp-panel" aria-label="Details">
        {startingMonitor ? <StartMonitorPanel key={canvasKey} graph={graph} disabled={issues.length > 0} onClose={() => setStartingMonitor(false)} />
          : previewed ? <section className="cp-panel-section" aria-label="Library card">
            <CardView entry={previewed} />
            <div className="cp-panel-actions">
              <button type="button" className="is-primary" onClick={() => add(previewed)}>Add to graph</button>
            </div>
          </section>
            : selected && <NodePanel graph={graph} library={library} issues={issues} selected={selected} values={values} onChange={setGraph} onRemove={remove} />}
      </aside>}
    </div>
  </section>;
}
