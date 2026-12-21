import { Bot } from "lucide-react";
import { hasWaitingReview, stageLabel } from "./curation";
import type { LibraryEntry, Role } from "./graph";

const ROLES: { role: Role; label: string }[] = [
  { role: "transform", label: "Transforms" },
  { role: "model", label: "Models" },
  { role: "calibrator", label: "Calibrators" },
  { role: "rule", label: "Rules" },
  { role: "post-processing", label: "Post-processing" },
];

/** The components a graph can use, grouped by role. Choosing one opens its card. */
export function ComponentLibrary({ entries, open, onOpen }: {
  entries: LibraryEntry[]; open?: string; onOpen: (component: string) => void;
}) {
  return <nav className="cp-library" aria-label="Component library">
    <h2>Library</h2>
    {ROLES.map(({ role, label }) => {
      const members = entries.filter(entry => entry.card.role === role);
      return members.length > 0 && <section key={role}>
        <h3>{label}</h3>
        <ul>{members.map(entry => <li key={entry.component}>
          <button type="button" className={`cp-library-item${open === entry.component ? " is-open" : ""}`}
            aria-current={open === entry.component ? "true" : undefined} onClick={() => onOpen(entry.component)}>
            <span className="cp-library-title">{entry.card.title}
              {entry.author.kind === "agent" && <span className="cp-agent-mark" title="Written by an agent"><Bot size={12} aria-hidden />Agent</span>}
              {!entry.builtIn && entry.stage && <span className={`cp-stage-mark${hasWaitingReview(entry.promotions) ? " is-waiting" : ""}`}>
                {stageLabel(entry.stage, entry.reviewedFor, entry.promotions)}
              </span>}
            </span>
            <small>{entry.card.description}</small>
          </button>
        </li>)}</ul>
      </section>;
    })}
  </nav>;
}
