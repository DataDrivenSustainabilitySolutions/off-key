import { useMemo, useRef, useState } from "react";
import { getErrorMessage } from "@/lib/errors";
import { CardView } from "./CardView";
import { ComponentLibrary } from "./ComponentLibrary";
import { ComposerCanvas } from "./ComposerCanvas";
import { NodePanel } from "./NodePanel";
import { addNode, GRAPH_FORMAT, graphIssues, libraryOf, parseGraph, removeItem, type Graph, type LibraryEntry } from "./graph";
import { placeAll, placeNew, type Positions } from "./layout";
import libraryText from "./fixtures/library.json?raw";
import exampleText from "./fixtures/oven.graph.json?raw";
import "./composer.css";

const ENTRIES = JSON.parse(libraryText) as LibraryEntry[];
const EXAMPLE = parseGraph(exampleText);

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
 * It edits a graph in the `aberration.graph/1` format; live monitors still run the pipeline editor's designs.
 */
export function GraphComposer() {
  const library = useMemo(() => libraryOf(ENTRIES), []);
  const [graph, setGraph] = useState<Graph>(EXAMPLE);
  const [positions, setPositions] = useState<Positions>(() => placeAll(EXAMPLE));
  const [chosen, setSelected] = useState<string>();
  const [preview, setPreview] = useState<string>();
  const [error, setError] = useState("");
  const [canvasKey, setCanvasKey] = useState(0);
  const file = useRef<HTMLInputElement>(null);
  const issues = useMemo(() => graphIssues(graph, library), [graph, library]);
  const selected = chosen && [...graph.inputs, ...graph.nodes].some(item => item.id === chosen) ? chosen : undefined;

  const open = (next: Graph) => {
    setGraph(next); setPositions(placeAll(next)); setSelected(undefined); setPreview(undefined); setError("");
    setCanvasKey(key => key + 1);
  };
  const remove = (id: string) => { setGraph(removeItem(graph, id)); setSelected(undefined); };
  const add = (entry: LibraryEntry) => {
    const { graph: next, id } = addNode(graph, entry);
    setGraph(next); setPositions({ ...positions, [id]: placeNew(positions) }); setSelected(id); setPreview(undefined);
  };
  const addInput = () => {
    const taken = new Set([...graph.inputs.map(input => input.id), ...graph.nodes.map(node => node.id)]);
    let id = "reading";
    for (let n = 2; taken.has(id); n += 1) id = `reading-${n}`;
    setGraph({ ...graph, inputs: [...graph.inputs, { id, reading: { source: "", entity: "", field: "" } }] });
    setPositions({ ...positions, [id]: placeNew(positions, 0) });
    setSelected(id); setPreview(undefined);
  };
  const previewed = preview ? library.get(preview) : undefined;

  return <section className="cp-composer" aria-label="Graph composer">
    <header className="cp-toolbar">
      <label className="cp-title">Graph title
        <input value={graph.title} onChange={event => setGraph({ ...graph, title: event.target.value })} /></label>
      <div className="cp-toolbar-actions">
        <button type="button" onClick={() => open(emptyGraph())}>New graph</button>
        <button type="button" onClick={() => open(EXAMPLE)}>Open example</button>
        <button type="button" onClick={() => file.current?.click()}>Open file</button>
        <button type="button" onClick={() => download(graph)}>Save file</button>
        <button type="button" onClick={addInput}>Add reading</button>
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
      A preview of graphs made of components. Draw a wire from an output dot to an input dot: wires only join ports whose
      types fit, and each wire says what it carries. Choose a step for its card and settings. Live monitors still run the
      designs made in the pipeline editor.
    </p>
    {error && <p className="cp-error" role="alert">{error}</p>}
    <p className={`cp-status${issues.length ? " has-issues" : ""}`} role="status">
      {issues.length ? `${issues.length} ${issues.length === 1 ? "thing keeps" : "things keep"} this graph from running. Select a step for details.`
        : "This graph is complete: every input has a wire and every setting is in range."}
      {issues.some(issue => !issue.node) && ` ${issues.filter(issue => !issue.node).map(issue => issue.message).join(" ")}`}
    </p>
    <div className={`cp-workspace${previewed || selected ? " has-panel" : ""}`}>
      <ComponentLibrary entries={ENTRIES} open={preview} onOpen={component => { setPreview(component); setSelected(undefined); }} />
      <ComposerCanvas key={canvasKey} graph={graph} library={library} issues={issues} positions={positions} selected={selected}
        onChange={setGraph} onMove={setPositions} onSelect={id => { setSelected(id); if (id) setPreview(undefined); }} />
      {(previewed || selected) && <aside className="cp-panel" aria-label="Details">
        {previewed ? <section className="cp-panel-section" aria-label="Library card">
          <CardView entry={previewed} />
          <div className="cp-panel-actions">
            <button type="button" className="is-primary" onClick={() => add(previewed)}>Add to graph</button>
          </div>
        </section>
          : selected && <NodePanel graph={graph} library={library} issues={issues} selected={selected} onChange={setGraph} onRemove={remove} />}
      </aside>}
    </div>
  </section>;
}
