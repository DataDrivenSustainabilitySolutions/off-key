import { Link } from "react-router-dom";
import { FlaskConical, GitBranch } from "lucide-react";
import type { DesignPart, TestPart } from "@/types/api.generated";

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

/** Legacy test attachment shown in older conversations. */
export function TestSummary({ part }: { part: TestPart }) {
  return <section className="chat-panel chat-test" aria-label="Test">
    <header className="chat-panel-head">
      <FlaskConical size={16} aria-hidden="true" />
      <h2>Test on history</h2>
      <span className="chat-muted">{part.run_id}</span>
    </header>
    <p className="chat-panel-note">
      Legacy Dojo runs are retired. Replay component graphs in <Link className="chat-link" to="/designs">Designs</Link>.
    </p>
  </section>;
}
