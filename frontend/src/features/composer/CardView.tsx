import { Bot } from "lucide-react";
import { typeName, type LibraryEntry, type Port } from "./graph";

const ROLE_HELP: Record<LibraryEntry["card"]["role"], string> = {
  transform: "Transform: turns values or features into features.",
  model: "Model: scores how unusual each tick looks.",
  calibrator: "Calibrator: turns a score into a p-value.",
  rule: "Rule: fires an event when something happened.",
  "post-processing": "Post-processing: turns an event into an alarm a member sees.",
};

function PortList({ label, ports }: { label: string; ports: Port[] }) {
  return <div className="cp-card-ports">
    <h4>{label}</h4>
    {ports.length === 0 ? <p className="cp-muted">None</p> : <ul>{ports.map(port => <li key={port.name}>
      <span className={`cp-swatch cp-type--${port.type}`} aria-hidden />
      <span><strong>{port.name}</strong> · {typeName(port.type, 2)}, {port.shape === "joint" ? "all features together" : "one feature at a time"}
        <small>{port.description}</small></span>
    </li>)}</ul>}
  </div>;
}

/** A component's card: what it does, who wrote it, its ports and its source. */
export function CardView({ entry }: { entry: LibraryEntry }) {
  const { card, author } = entry;
  const agent = author.kind === "agent";
  return <article className="cp-card" aria-label={`${card.title} card`}>
    <header>
      <h3>{card.title}</h3>
      {agent && <span className="cp-agent-mark" title="Written by an agent"><Bot size={12} aria-hidden />Agent</span>}
    </header>
    <p>{card.description}</p>
    <dl className="cp-card-facts">
      <dt>Role</dt><dd title={ROLE_HELP[card.role]}>{ROLE_HELP[card.role]}</dd>
      <dt>Method</dt><dd>{card.category}</dd>
      <dt>Version</dt><dd>{card.version}</dd>
      <dt>Author</dt><dd>{agent ? `Agent: ${author.name}` : author.name}{entry.builtIn ? ", built in" : ""}</dd>
      <dt>Learns</dt><dd>{card.learns ? "Yes, from what a member says about a tick" : "No"}</dd>
      <dt>Build</dt><dd><code title={entry.digest}>{entry.digest.slice(0, 19)}…</code></dd>
    </dl>
    <PortList label="Inputs" ports={card.inputs} />
    <PortList label="Outputs" ports={card.outputs} />
    <details className="cp-source">
      <summary>Source <code>{entry.source.path}</code></summary>
      <pre><code>{entry.source.text}</code></pre>
    </details>
  </article>;
}
