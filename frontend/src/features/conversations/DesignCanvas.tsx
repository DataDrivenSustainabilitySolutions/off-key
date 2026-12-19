import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { FlaskConical, GitBranch } from "lucide-react";
import { getErrorMessage } from "@/lib/errors";
import type { DesignPart, TestPart } from "@/types/api.generated";
import type { RunView } from "@/types/dojo.generated";
import { dojoApi } from "../dojo/api";
import { useDojoAccess } from "../dojo/access";
import { arrangeGraph } from "../pipelines/layout";
import { normalizeDefinition, normalizeLayout, type PipelineComponent } from "../pipelines/contracts";
import { pipelinesApi } from "../pipelines/api";
import type { GraphDocument } from "../pipelines/model";
import type * as Wire from "@/types/pipelines.generated";
import "../pipelines/pipelines.css";

const PipelineCanvas = lazy(() => import("../pipelines/PipelineCanvas"));
const ignore = () => {};

/** The design as the canvas draws it; a design without positions is arranged first. */
function useGraph(part: DesignPart) {
  const document = useMemo((): GraphDocument => ({
    definition: normalizeDefinition(part.definition as unknown as Wire.PipelineDefinition),
    layout: normalizeLayout((part.layout ?? undefined) as Wire.PipelineLayout | undefined),
  }), [part]);
  const placed = document.definition.nodes.every(node => document.layout.nodes[node.id]);
  const [arranged, setArranged] = useState<{ from: GraphDocument; to: GraphDocument }>();
  useEffect(() => {
    if (placed) return;
    let current = true;
    void arrangeGraph(document.definition, document.layout).then(layout => {
      if (current) setArranged({ from: document, to: { ...document, layout } });
    });
    return () => { current = false; };
  }, [document, placed]);
  return placed ? document : arranged?.from === document ? arranged.to : undefined;
}

let catalogue: Promise<PipelineComponent[]> | undefined;
const components = () => (catalogue ??= pipelinesApi.catalog().then(found => found.components)
  .catch((reason: unknown) => { catalogue = undefined; throw reason; }));

function useComponents() {
  const [found, setFound] = useState<{ components?: PipelineComponent[]; error?: string }>({});
  useEffect(() => {
    let current = true;
    void components().then(
      list => { if (current) setFound({ components: list }); },
      reason => { if (current) setFound({ error: getErrorMessage(reason) }); },
    );
    return () => { current = false; };
  }, []);
  return found;
}

/** The newest design of the conversation, as it would run, without editing. */
export function DesignCanvas({ part }: { part: DesignPart }) {
  const graph = useGraph(part);
  const { components: list, error } = useComponents();
  const steps = part.definition && Array.isArray((part.definition as { nodes?: unknown[] }).nodes)
    ? (part.definition as { nodes: unknown[] }).nodes.length : 0;
  return <section className="chat-panel chat-design" aria-label="Design">
    <header className="chat-panel-head">
      <GitBranch size={16} aria-hidden="true" />
      <h2>{part.name || "Pipeline"}</h2>
      <span className="chat-muted">{steps === 1 ? "1 step" : `${steps} steps`}</span>
    </header>
    <div className="chat-canvas">
      {error ? <p className="chat-panel-note" role="alert">The steps could not be loaded: {error}</p>
        : !graph || !list ? <p className="chat-panel-note" role="status">Drawing the design…</p>
        : <Suspense fallback={<p className="chat-panel-note" role="status">Drawing the design…</p>}>
          <PipelineCanvas document={graph} components={list} selection={[]} readOnly fitRequest={1}
            onSelect={ignore} onSelectionChange={ignore} onChange={ignore} onAdd={ignore} />
        </Suspense>}
    </div>
  </section>;
}

const RUN_STATES: Record<RunView["status"], string> = {
  queued: "Waiting to run", running: "Running", succeeded: "Finished", failed: "Failed", cancelled: "Cancelled",
};

/** The newest test of the conversation: how it went, and a way to its results in Designs. */
export function TestSummary({ part }: { part: TestPart }) {
  const allowed = useDojoAccess();
  const [run, setRun] = useState<{ id: string; view?: RunView; error?: string }>();
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    let timer: number | undefined;
    const read = () => void dojoApi.run(part.run_id, controller.signal).then(view => {
      setRun({ id: part.run_id, view });
      if (view.status === "queued" || view.status === "running") timer = window.setTimeout(read, 3000);
    }, reason => { if (!controller.signal.aborted) setRun({ id: part.run_id, error: getErrorMessage(reason) }); });
    read();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [allowed, part.run_id]);
  const shown = run?.id === part.run_id ? run : undefined;
  return <section className="chat-panel chat-test" aria-label="Test">
    <header className="chat-panel-head">
      <FlaskConical size={16} aria-hidden="true" />
      <h2>Test on history</h2>
      {shown?.view && <span className="chat-muted">{shown.view.name}</span>}
    </header>
    {!allowed ? <p className="chat-panel-note">Opening tests needs the “Use Designs” permission.</p>
      : shown?.error ? <p className="chat-panel-note" role="alert">{shown.error}</p>
      : !shown?.view ? <p className="chat-panel-note" role="status">Reading the test…</p>
      : <dl className="chat-stats">
        <div><dt>State</dt><dd>{RUN_STATES[shown.view.status]}</dd></div>
        <div><dt>Alarms</dt><dd>{shown.view.alarm_count}</dd></div>
      </dl>}
    {allowed && <Link className="chat-link" to={`/designs?run=${encodeURIComponent(part.run_id)}`}>See the run in Designs</Link>}
  </section>;
}
