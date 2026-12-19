import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Activity, CircleCheck, FlaskConical, GitBranch, Rocket } from "lucide-react";
import { reviewProposal } from "@/domain/monitoring/monitoringView";
import { getErrorMessage } from "@/lib/errors";
import type { MessageView } from "@/types/api.generated";
import { pipelinesApi } from "../pipelines/api";
import type { PipelineProposal } from "../pipelines/contracts";
import { useOptionalCatalogue } from "../workspace/catalogue-context";
import { ComponentCard, ReplayCard } from "./ComponentCards";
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

const PROPOSAL_STATES: Record<PipelineProposal["status"], string> = {
  open: "Ready for you to start",
  accepted: "Started",
  declined: "Declined",
  withdrawn: "Withdrawn by the agent",
};

/** The hand-off: the member reviews the proposal and starts it in shadow or live. */
function Proposal({ id }: { id: string }) {
  const [found, setFound] = useState<{ id: string; proposal?: PipelineProposal; error?: string }>();
  useEffect(() => {
    const controller = new AbortController();
    void pipelinesApi.proposal(id, controller.signal).then(
      proposal => setFound({ id, proposal }),
      reason => { if (!controller.signal.aborted) setFound({ id, error: getErrorMessage(reason) }); },
    );
    return () => controller.abort();
  }, [id]);
  const shown = found?.id === id ? found : undefined;
  const proposal = shown?.proposal;
  const review = `/?${reviewProposal(new URLSearchParams(), id).toString()}`;
  return <section className="chat-handoff" aria-label="Proposal">
    <header>
      <CircleCheck size={16} aria-hidden="true" />
      <h3>{proposal ? proposal.name : "A design to start"}</h3>
      {proposal && <span className="chat-muted">{PROPOSAL_STATES[proposal.status]}</span>}
    </header>
    {shown?.error && <p className="chat-error" role="alert">{shown.error}</p>}
    {(!proposal || proposal.status === "open") && <Link className="chat-handoff-action" to={review}>
      <Rocket size={16} aria-hidden="true" />
      <span><strong>Review and start</strong>
        <small>Opens the design with its readings bound. There you start it in shadow, which raises no alarms, or live.</small></span>
    </Link>}
    <p className="chat-muted">The agent cannot start it. You decide.</p>
  </section>;
}

/** One message's parts beside its text: its steps, readings, the design, a test, a hand-off, a component, a replay and choices. */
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
      case "steps": return <Steps key={index} steps={part.steps} />;
      case "design": return <DesignChip key={index} part={part} current={designMessage === message.id}
        onShow={() => onShowDesign(message)} />;
      case "test": return <TestChip key={index} runId={part.run_id} />;
      case "proposal": return <Proposal key={index} id={part.proposal_id} />;
      case "component": return <ComponentCard key={index} id={part.component_id} />;
      case "replay": return <ReplayCard key={index} componentId={part.component_id} replayId={part.replay_id} />;
      case "choices": return <div key={index} className="chat-choices" role="group" aria-label={part.question}>
        <p>{part.question}</p>
        <div>{part.options.map(option => <button key={option} type="button" className="chat-choice"
          disabled={!canChoose} onClick={() => onChoose(option)}>{option}</button>)}</div>
      </div>;
    }
    return null;
  })}</>;
}
