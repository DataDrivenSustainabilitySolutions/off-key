import { Link } from "react-router-dom";
import {
  Activity,
  CircleCheck,
  Cpu,
  Database,
  FlaskConical,
  GitBranch,
  HeartPulse,
  Layers,
  Puzzle,
  Radio,
  Rocket,
  Server,
  TriangleAlert,
} from "lucide-react";
import type { MessageView, Reference } from "@/types/api.generated";
import { useOptionalCatalogue } from "../workspace/catalogue-context";
import { ComponentCard, ReplayCard } from "./ComponentCards";
import { GraphCard } from "./GraphCard";
import { blocks, inlineMarkdown, stepLine, type Part } from "./model";

function Inline({ text }: { text: string }) {
  return <>{inlineMarkdown(text).map((piece, index) => piece.kind === "strong" ? <strong key={index}>{piece.text}</strong>
    : piece.kind === "code" ? <code key={index}>{piece.text}</code> : <span key={index}>{piece.text}</span>)}</>;
}

/** An agent's text: paragraphs and lists, with bold and code inside them. */
function AgentText({ text }: { text: string }) {
  return <div className="chat-text">{blocks(text).map((block, index) => block.kind === "list"
    ? <ul key={index}>{block.items.map((item, at) => <li key={at}><Inline text={item} /></li>)}</ul>
    : <p key={index}><Inline text={block.text} /></p>)}</div>;
}

/** Readings as chips that open them in Sources. */
export function Readings({ ids }: { ids: string[] }) {
  const readings = useOptionalCatalogue()?.document.readings;
  return <ul className="chat-chips" aria-label="Readings">
    {ids.map(id => {
      const reading = readings?.find(candidate => candidate.id === id);
      return <li key={id}><Link className="chat-chip" to={`/sources?reading=${encodeURIComponent(id)}`}
        title={reading ? `Open ${reading.label} in Sources` : `Open ${id} in Sources`}>
        <Activity size={13} aria-hidden="true" /><span>{reading?.label ?? id}</span>
      </Link></li>;
    })}
  </ul>;
}

function referenceHref(ref: Reference): string {
  switch (ref.kind) {
    case "monitor": return `/?service=${encodeURIComponent(ref.id)}`;
    case "dataset": return `/designs?dataset=${encodeURIComponent(ref.id)}`;
    case "component": return `/designs?component=${encodeURIComponent(ref.id)}`;
    case "graph": return `/designs?saved=${encodeURIComponent(ref.id)}`;
    case "device": return `/details/${encodeURIComponent(ref.id)}`;
    case "broker": return `/details/broker/${encodeURIComponent(ref.id)}`;
    case "group": return `/sources?source=${encodeURIComponent(`group:${ref.id}`)}`;
    case "alarm": return "/anomalies";
    case "health": return "/";
  }
}

function ReferenceIcon({ kind }: { kind: Reference["kind"] }) {
  switch (kind) {
    case "monitor": return <Radio size={13} aria-hidden="true" />;
    case "dataset": return <Database size={13} aria-hidden="true" />;
    case "component": return <Puzzle size={13} aria-hidden="true" />;
    case "graph": return <GitBranch size={13} aria-hidden="true" />;
    case "device": return <Cpu size={13} aria-hidden="true" />;
    case "broker": return <Server size={13} aria-hidden="true" />;
    case "group": return <Layers size={13} aria-hidden="true" />;
    case "alarm": return <TriangleAlert size={13} aria-hidden="true" />;
    case "health": return <HeartPulse size={13} aria-hidden="true" />;
  }
}

/** Structured references to monitors, datasets, graphs, components, devices, brokers, or system health. */
export function References({ items }: { items: Reference[] }) {
  const doc = useOptionalCatalogue()?.document;
  const resolveLabel = (ref: Reference) => {
    if (ref.label) return ref.label;
    if (ref.kind === "device") return doc?.devices.find(item => item.id === ref.id)?.label ?? ref.id;
    if (ref.kind === "broker") return doc?.brokers.find(item => item.id === ref.id)?.label ?? ref.id;
    if (ref.kind === "group") return doc?.groups.find(item => item.id === ref.id)?.label ?? ref.id;
    if (ref.kind === "health") return "System health";
    return ref.id;
  };
  return <ul className="chat-chips" aria-label="References">
    {items.map(ref => {
      const label = resolveLabel(ref);
      const windowNote = ref.start || ref.end ? ` (${ref.start ?? ""}..${ref.end ?? ""})` : "";
      return <li key={`${ref.kind}:${ref.id}`}>
        <Link className="chat-chip" to={referenceHref(ref)} title={`Open ${label}${windowNote}`}>
          <ReferenceIcon kind={ref.kind} />
          <span>{label}</span>
        </Link>
      </li>;
    })}
  </ul>;
}

/** What the agent did to answer, folded to one line until the member opens it. */
function Steps({ steps }: { steps: Extract<Part, { type: "steps" }>["steps"] }) {
  const readings = useOptionalCatalogue()?.document.readings;
  const label = (id?: string | null) => id ? readings?.find(candidate => candidate.id === id)?.label : undefined;
  return <details className="chat-steps">
    <summary>{steps.length === 1 ? "1 step" : `${steps.length} steps`}</summary>
    <ol>{steps.map((step, index) => <li key={index} className={step.failed ? "chat-step-failed" : undefined}>
      {stepLine(step, label(step.reading_id))}
    </li>)}</ol>
  </details>;
}

function DesignChip({ part, current, onShow }: { part: Extract<Part, { type: "design" }>; current: boolean; onShow?: () => void }) {
  const nodes = (part.definition as { nodes?: unknown[] }).nodes;
  const steps = Array.isArray(nodes) ? nodes.length : 0;
  return <button type="button" className="chat-card-line" onClick={onShow} aria-pressed={current}>
    <GitBranch size={14} aria-hidden="true" />
    <span>{part.name || "Design"} · {steps === 1 ? "1 step" : `${steps} steps`}</span>
    <span className="chat-muted">{current ? "On the canvas" : "Show on the canvas"}</span>
  </button>;
}

function TestChip({ runId }: { runId: string }) {
  return <Link className="chat-card-line" to={`/designs?run=${encodeURIComponent(runId)}`}>
    <FlaskConical size={14} aria-hidden="true" /><span>Test on history</span><span className="chat-muted">See the run in Designs</span>
  </Link>;
}

/** A historical proposal hand-off linking to the graph composer. */
function Proposal({ id }: { id: string }) {
  return <section className="chat-handoff" aria-label="Proposal">
    <header>
      <CircleCheck size={16} aria-hidden="true" />
      <h3>A design to start</h3>
      <span className="chat-muted">{id}</span>
    </header>
    <Link className="chat-handoff-action" to="/designs">
      <Rocket size={16} aria-hidden="true" />
      <span><strong>Open Designs</strong>
        <small>Start component-graph monitors in shadow or live mode from the graph composer.</small></span>
    </Link>
  </section>;
}

/** One message's parts beside its text: its steps, readings, references, the design, a test, a hand-off, a component, a replay and choices. */
export function MessageParts({ message, designMessage, canChoose, onShowDesign, onChoose }: {
  message: MessageView;
  /** The message whose design the canvas shows. */
  designMessage?: number;
  canChoose: boolean;
  onShowDesign: (message: MessageView) => void;
  onChoose: (option: string) => void;
}) {
  return <>{message.parts.map((part, index) => {
    switch (part.type) {
      case "text": return message.author === "member"
        ? <p key={index} className="chat-member-text">{part.text}</p> : <AgentText key={index} text={part.text} />;
      case "readings": return <Readings key={index} ids={part.reading_ids} />;
      case "references": return <References key={index} items={part.references} />;
      case "steps": return <Steps key={index} steps={part.steps} />;
      case "design": return <DesignChip key={index} part={part} current={designMessage === message.id}
        onShow={() => onShowDesign(message)} />;
      case "test": return <TestChip key={index} runId={part.run_id} />;
      case "proposal": return <Proposal key={index} id={part.proposal_id} />;
      case "component": return <ComponentCard key={index} id={part.component_id} />;
      case "replay": return <ReplayCard key={index} componentId={part.component_id} replayId={part.replay_id} />;
      case "graph": return <GraphCard key={index} part={part} />;
      case "choices": return <div key={index} className="chat-choices" role="group" aria-label={part.question}>
        <p>{part.question}</p>
        <div>{part.options.map(option => <button key={option} type="button" className="chat-choice"
          disabled={!canChoose} onClick={() => onChoose(option)}>{option}</button>)}</div>
      </div>;
    }
    return null;
  })}</>;
}
