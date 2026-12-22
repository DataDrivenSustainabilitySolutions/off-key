import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { getErrorMessage } from "@/lib/errors";
import type { SavedGraphSummary } from "@/types/api.generated";
import { CardView } from "./CardView";
import { ComponentLibrary } from "./ComponentLibrary";
import { ComposerCanvas } from "./ComposerCanvas";
import { NodePanel } from "./NodePanel";
import { ReplayScrubber } from "./ReplayScrubber";
import { StartMonitorPanel } from "./StartMonitorPanel";
import { composerApi, mergeLibraryEntries, toLibraryEntry } from "./api";
import { readingsOf, type ReadingTicks } from "./browserReplay";
import type { ReplayReply, ReplayRequest } from "./replayWorker";
import { anyFirings, parseRecording, peakAttributedTick, tickAttributions, type Recording } from "./recording";
import { addNode, GRAPH_FORMAT, graphDigest, graphIssues, inputReadings, libraryOf, parseGraph, removeItem, type Graph, type LibraryEntry } from "./graph";
import { placeAll, placeNew, type Positions } from "./layout";
import { BUILT_IN_ENTRIES, downloadGraphJson } from "./graphMeta";
import { composerTemplates } from "./templates";
import exampleText from "./fixtures/oven.graph.json?raw";
import "./composer.css";

/** A replay in the browser has no fuel budget, so one that runs longer than this is stopped. */
const BROWSER_LIMIT_MS = 30_000;
const READING_NAME_ISSUE = "Name the source, entity and field of every reading.";
const loadExample = () => import("./fixtures/oven.recording.jsonl?raw").then(module => parseRecording(module.default));
const EXAMPLE = parseGraph(exampleText);
const EXAMPLE_INPUTS = EXAMPLE.inputs
  .map(input => "readings" in input ? `${input.id} (${input.readings.length} readings)` : input.id).join(" and ");
const sameInputs = (a: Graph["inputs"], b: Graph["inputs"]) => JSON.stringify(a) === JSON.stringify(b);
type Readings = { inputs: Graph["inputs"]; ticks: ReadingTicks };
type StartPrefill = {
  displayName?: string;
  shadow?: boolean;
  maxStaleMs?: number | null;
  bindings?: Record<string, string[]>;
};

type MonitorComponentGraph = {
  graph?: unknown;
  bindings?: Array<{ input_key?: unknown; reading_id?: unknown }>;
  input_lanes?: Record<string, unknown>;
  max_stale_ms?: number | null;
};

function extractMonitorBindings(cg: MonitorComponentGraph): Record<string, string[]> {
  const byKey = new Map<string, string>();
  if (Array.isArray(cg.bindings)) {
    for (const item of cg.bindings) {
      if (typeof item?.input_key === "string" && typeof item?.reading_id === "string") {
        byKey.set(item.input_key, item.reading_id);
      }
    }
  }
  const result: Record<string, string[]> = {};
  if (cg.input_lanes && typeof cg.input_lanes === "object") {
    for (const [inputId, keys] of Object.entries(cg.input_lanes)) {
      if (Array.isArray(keys)) {
        result[inputId] = keys.map(key => (typeof key === "string" ? byKey.get(key) ?? "" : ""));
      }
    }
  }
  return result;
}

const emptyGraph = (): Graph => ({
  format: GRAPH_FORMAT, title: "New graph",
  inputs: [{ id: "reading", reading: { source: "", entity: "", field: "" } }], nodes: [], wires: [],
});

/**
 * The graph composer: any component from the library, wired wherever the ports' types fit.
 * It edits a graph in the `aberration.graph/1` format, replays it in the browser, and starts live or shadow monitors.
 */
export function GraphComposer() {
  const { can } = useAuth();
  const canManageMonitors = can("manage_monitors");
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const componentParam = searchParams.get("component") ?? undefined;
  const savedParam = searchParams.get("saved") ?? undefined;
  const monitorParam = searchParams.get("monitor") ?? undefined;
  const liveParam = searchParams.get("live") === "1";
  const readingParam = searchParams.get("reading") ?? undefined;
  const [liveEntries, setLiveEntries] = useState<LibraryEntry[]>([]);
  const entries = useMemo(() => mergeLibraryEntries(BUILT_IN_ENTRIES, liveEntries), [liveEntries]);
  const library = useMemo(() => libraryOf(entries), [entries]);
  const [graph, setGraph] = useState<Graph>(EXAMPLE);
  const [positions, setPositions] = useState<Positions>(() => placeAll(EXAMPLE));
  const [savedGraphs, setSavedGraphs] = useState<SavedGraphSummary[]>([]);
  const [savedId, setSavedId] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [chosen, setSelected] = useState<string>();
  const [preview, setPreview] = useState<string>();
  const [startingMonitor, setStartingMonitor] = useState(false);
  const [startPrefill, setStartPrefill] = useState<StartPrefill>();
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
    if (!canManageMonitors) return;
    const controller = new AbortController();
    void composerApi.loadLiveLibraryEntries({ signal: controller.signal })
      .then(loaded => { if (!controller.signal.aborted) setLiveEntries(loaded); })
      .catch(() => { /* Fall back to the built-in component library when the API is unavailable. */ });
    void composerApi.listSavedGraphs({ signal: controller.signal })
      .then(loaded => { if (!controller.signal.aborted) setSavedGraphs(loaded); })
      .catch(() => { /* Saved graphs require an authenticated backend session. */ });
    return () => controller.abort();
  }, [canManageMonitors]);

  const refreshComponent = useCallback(async (componentId: string) => {
    const view = await composerApi.getComponent(componentId);
    const updated = toLibraryEntry(view);
    if (!updated) return;
    setLiveEntries(previous => {
      const rest = previous.filter(item => item.id !== componentId && item.component !== updated.component);
      return [...rest, updated];
    });
  }, []);

  useEffect(() => {
    let current = true;
    void graphDigest(graph).then(value => { if (current) setDigest(value); });
    return () => { current = false; };
  }, [graph]);
  const events = useMemo(() => recording ? anyFirings(recording) : [], [recording]);
  const currentTick = recording?.ticks[Math.min(tick, Math.max(recording.ticks.length - 1, 0))];
  const values = currentTick?.ports;
  const showRecording = useCallback((next: Recording, made?: string) => {
    setRecording(next);
    setCaption(made);
    setError("");
    setTick(anyFirings(next)[0] ?? peakAttributedTick(next) ?? 0);
  }, []);
  const notice = recording && digest && recording.header.graph !== digest
    ? "This recording was made for another version of this graph. Ports it does not know show no value." : undefined;
  const issues = useMemo(() => graphIssues(graph, library), [graph, library]);
  const startIssues = useMemo(
    () => issues.filter(issue => issue.message !== READING_NAME_ISSUE),
    [issues],
  );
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
  const open = useCallback((next: Graph, customPositions?: Positions, loadedId?: string) => {
    stopReplay();
    readings.current = undefined;
    setGraph(next);
    setPositions(customPositions && Object.keys(customPositions).length > 0 ? customPositions : placeAll(next));
    setSavedId(loadedId);
    setSelected(undefined); setPreview(undefined); setError(""); setRecording(undefined);
    setStartPrefill(undefined); setStartingMonitor(false);
    setCanvasKey(key => key + 1);
  }, [stopReplay]);

  useEffect(() => {
    if (!componentParam || !canManageMonitors) return;
    const controller = new AbortController();
    void composerApi.getComponent(componentParam, { signal: controller.signal })
      .then(view => {
        if (controller.signal.aborted) return;
        const entry = toLibraryEntry(view);
        if (!entry) return;
        setLiveEntries(previous => [...previous.filter(item => item.id !== entry.id && item.component !== entry.component), entry]);
        setPreview(entry.component);
        setSelected(undefined);
        setStartingMonitor(false);
      })
      .catch(reason => { if (!controller.signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, [componentParam, canManageMonitors]);

  useEffect(() => {
    if (!savedParam || !canManageMonitors) return;
    const controller = new AbortController();
    void composerApi.getSavedGraph(savedParam, { signal: controller.signal })
      .then(loaded => {
        if (controller.signal.aborted) return;
        const parsed = parseGraph(JSON.stringify(loaded.graph));
        open(parsed, loaded.layout as Positions | undefined, loaded.id);
      })
      .catch(reason => { if (!controller.signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, [savedParam, canManageMonitors, open]);

  useEffect(() => {
    if (!monitorParam || !canManageMonitors) return;
    const controller = new AbortController();
    void composerApi.getMonitor(monitorParam, { signal: controller.signal })
      .then(detail => {
        if (controller.signal.aborted) return;
        const cg = (detail.configuration as { component_graph?: MonitorComponentGraph } | undefined)?.component_graph;
        if (!cg?.graph) {
          setError("This monitor does not carry a component graph.");
          return;
        }
        const parsed = parseGraph(JSON.stringify(cg.graph));
        open(parsed);
        const prefill: StartPrefill = {
          displayName: detail.display_name ?? parsed.title,
          shadow: liveParam ? false : Boolean(detail.shadow),
          maxStaleMs: cg.max_stale_ms ?? null,
          bindings: extractMonitorBindings(cg),
        };
        setStartPrefill(prefill);
        if (liveParam) setStartingMonitor(true);
      })
      .catch(reason => { if (!controller.signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, [monitorParam, liveParam, canManageMonitors, open]);

  const effectiveStartBindings = useMemo(() => {
    if (startPrefill?.bindings) return startPrefill.bindings;
    if (readingParam && graph.inputs[0]) return { [graph.inputs[0].id]: [readingParam] };
    return undefined;
  }, [startPrefill?.bindings, readingParam, graph.inputs]);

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
  /** Serialize loaded recording/example ticks into CSV for server-side replay. */
  const ticksToReadingsCsv = (target: Graph, sourceTicks: ReadingTicks): string => {
    const columns: Array<{ inputId: string; width: number; lane: number; header: string }> = [];
    for (const input of target.inputs) {
      const width = inputReadings(input).length;
      for (let lane = 0; lane < width; lane += 1) {
        columns.push({ inputId: input.id, width, lane, header: width === 1 ? input.id : `${input.id}[${lane}]` });
      }
    }
    const rows = [`time,${columns.map(col => col.header).join(",")}`];
    for (const item of sourceTicks) {
      const cells = columns.map(({ inputId, width, lane }) => {
        const raw = item.ports[inputId];
        const value = width === 1 ? (Array.isArray(raw) ? raw[0] : raw) : (Array.isArray(raw) ? raw[lane] : undefined);
        return typeof value === "number" && Number.isFinite(value) ? String(value) : "";
      });
      rows.push(`${Math.round(item.time)},${cells.join(",")}`);
    }
    return `${rows.join("\n")}\n`;
  };
  const hasRemoteStep = graph.nodes.some(node => Boolean(library.get(node.component)?.runtime?.startsWith("remote-")));
  /** Runs this graph on the readings of the open recording, or of the example, in a browser worker or on the server for remote models. */
  const replayHere = async () => {
    stopReplay();
    const request = opened.current;
    setRunning(true);
    setError("");
    try {
      const kept = readings.current && sameInputs(readings.current.inputs, graph.inputs) ? readings.current.ticks : undefined;
      const ticks = kept ?? (sameInputs(EXAMPLE.inputs, graph.inputs) ? readingsOf(await loadExample(), EXAMPLE) : undefined);
      if (hasRemoteStep) {
        const boundAll = Boolean(
          effectiveStartBindings &&
          graph.inputs.length > 0 &&
          graph.inputs.every(input => {
            const slots = effectiveStartBindings[input.id];
            return Array.isArray(slots) && slots.length === inputReadings(input).length && slots.every(Boolean);
          }),
        );
        const payload = ticks
          ? { graph: graph as unknown as Record<string, unknown>, readings_csv: ticksToReadingsCsv(graph, ticks), include_recording: true }
          : boundAll
            ? { graph: graph as unknown as Record<string, unknown>, bindings: effectiveStartBindings, days: 7, include_recording: true }
            : null;
        if (!payload) {
          throw new Error(
            "Open a recording (or open this graph from a reading or chat with bindings) before replaying a server-hosted model.",
          );
        }
        const replayed = await composerApi.replayGraph(payload);
        if (opened.current !== request) return;
        if (!replayed.recording) {
          throw new Error(replayed.failure?.reason || "The server replay returned no recording.");
        }
        const parsed = parseRecording(replayed.recording);
        showRecording(
          parsed,
          `Replayed on the server in ${Math.round(replayed.seconds * 1000)} ms (${replayed.ticks} ticks).`,
        );
        return;
      }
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
  const templates = useMemo(() => composerTemplates(library), [library]);
  const scrubberAttributions = useMemo(
    () => tickAttributions(currentTick, graph, { bindings: effectiveStartBindings }),
    [currentTick, graph, effectiveStartBindings],
  );
  const selectedAttributions = useMemo(
    () => selected ? tickAttributions(currentTick, graph, { nodeId: selected, bindings: effectiveStartBindings }) : [],
    [currentTick, graph, selected, effectiveStartBindings],
  );
  const previewed = preview ? library.get(preview) : undefined;
  const hasPanel = Boolean(startingMonitor || previewed || selected);

  return <section className="cp-composer" aria-label="Graph composer">
    <header className="cp-toolbar">
      <label className="cp-title">Graph title
        <input value={graph.title} onChange={event => setGraph({ ...graph, title: event.target.value })} /></label>
      <div className="cp-toolbar-actions">
        {canManageMonitors && savedGraphs.length > 0 && <select aria-label="Saved graphs" value={savedId ?? ""}
          onChange={event => void openSaved(event.target.value)}>
          <option value="">Saved graphs ({savedGraphs.length})</option>
          {savedGraphs.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>}
        {canManageMonitors && <button type="button" disabled={saving} onClick={() => void saveToServer()}>
          {saving ? "Saving…" : savedId ? "Save" : "Save graph"}</button>}
        {canManageMonitors && savedId && <button type="button"
          onClick={() => navigate(`/chat?saved=${encodeURIComponent(savedId)}&label=${encodeURIComponent(graph.title.trim() || "Saved graph")}`)}>
          Ask in chat</button>}
        {canManageMonitors && savedId && <button type="button" onClick={() => void deleteSaved()}>Delete saved</button>}
        {templates.length > 0 && <select aria-label="Starter templates" value=""
          onChange={event => {
            const chosenTemplate = templates.find(item => item.id === event.target.value);
            if (chosenTemplate) open(chosenTemplate.build());
          }}>
          <option value="">Templates…</option>
          {templates.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>}
        <button type="button" onClick={() => open(emptyGraph())}>New graph</button>
        <button type="button" onClick={() => open(EXAMPLE)}>Open example</button>
        <button type="button" onClick={() => file.current?.click()}>Open file</button>
        <button type="button" onClick={() => downloadGraphJson(graph)}>Save file</button>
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
          {running ? "Replaying…" : hasRemoteStep ? "Replay on server" : "Replay in the browser"}</button>
        <button type="button" onClick={() => recordingFile.current?.click()}>Open recording</button>
        {recording && <button type="button" onClick={() => { stopReplay(); setRecording(undefined); }}>Close replay</button>}
        {canManageMonitors && <button type="button" className="is-primary" disabled={startIssues.length > 0}
          title={startIssues.length ? "Fix what keeps this graph from running first." : undefined}
          onClick={() => { setStartingMonitor(openPanel => !openPanel); setPreview(undefined); setSelected(undefined); }}>
          Start monitor</button>}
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
    {recording && <ReplayScrubber key={`${recording.header.graph}:${recording.header.from}:${canvasKey}`} recording={recording} tick={tick} events={events} onTick={setTick} notice={notice} caption={caption} attributions={scrubberAttributions} />}
    <div className={`cp-workspace${hasPanel ? " has-panel" : ""}`}>
      <ComponentLibrary entries={entries} open={preview} onOpen={component => { setPreview(component); setSelected(undefined); setStartingMonitor(false); }} />
      <ComposerCanvas key={canvasKey} graph={graph} library={library} issues={issues} positions={positions} selected={selected} values={values}
        onChange={setGraph} onMove={setPositions} onSelect={id => { setSelected(id); if (id) { setPreview(undefined); setStartingMonitor(false); } }} />
      {hasPanel && <aside className="cp-panel" aria-label="Details">
        {startingMonitor ? <StartMonitorPanel
          key={`${canvasKey}:${startPrefill?.shadow ?? "default"}:${readingParam ?? ""}`}
          graph={graph}
          library={library}
          disabled={startIssues.length > 0}
          initialDisplayName={startPrefill?.displayName}
          initialShadow={startPrefill?.shadow}
          initialMaxStaleMs={startPrefill?.maxStaleMs}
          initialBindings={effectiveStartBindings}
          onClose={() => setStartingMonitor(false)}
        />
          : previewed ? <section className="cp-panel-section" aria-label="Library card">
            <CardView entry={previewed} canCurate={canManageMonitors} onRefresh={refreshComponent} />
            <div className="cp-panel-actions">
              <button type="button" className="is-primary" onClick={() => add(previewed)}>Add to graph</button>
              {canManageMonitors && previewed.id && <button type="button"
                onClick={() => navigate(`/chat?component=${encodeURIComponent(previewed.id!)}&label=${encodeURIComponent(previewed.card.title)}`)}>
                Ask in chat</button>}
            </div>
          </section>
            : selected && <NodePanel graph={graph} library={library} issues={issues} selected={selected} values={values} attributions={selectedAttributions} onChange={setGraph} onRemove={remove} />}
      </aside>}
    </div>
  </section>;
}
