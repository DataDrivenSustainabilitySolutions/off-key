import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { FlaskConical, GitBranch } from "lucide-react";
import { getErrorMessage } from "@/lib/errors";
import type { DesignPart, TestPart } from "@/types/api.generated";
import type { RunView } from "@/types/dojo.generated";
import { dojoApi } from "../dojo/api";
import { useDojoAccess } from "../dojo/access";

/** Summary of a design shared in a conversation, with a link to the graph composer. */
export function DesignCanvas({ part }: { part: DesignPart }) {
  const steps = part.definition && Array.isArray((part.definition as { nodes?: unknown[] }).nodes)
    ? (part.definition as { nodes: unknown[] }).nodes.length : 0;
  return <section className="chat-panel chat-design" aria-label="Design">
    <header className="chat-panel-head">
      <GitBranch size={16} aria-hidden="true" />
      <h2>{part.name || "Graph"}</h2>
      <span className="chat-muted">{steps === 1 ? "1 step" : `${steps} steps`}</span>
    </header>
    <p className="chat-panel-note">
      Open the graph composer in <Link className="chat-link" to="/designs">Designs</Link> to inspect or start a component-graph monitor.
    </p>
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
