import type { MentionItem, MentionKind } from "./mentions";

const KIND_LABELS: Record<MentionKind, string> = {
  component: "Component",
  graph: "Graph",
  reading: "Reading",
};

/** Keyboard-navigable popover for `@`-mentioning components, saved graphs, and readings in chat. */
export function MentionPicker({
  items,
  activeIndex,
  onPick,
}: {
  items: MentionItem[];
  activeIndex: number;
  onPick: (item: MentionItem) => void;
}) {
  if (!items.length) return null;
  return <ul className="chat-mentions" role="listbox" aria-label="Mention a component, graph, or reading">
    {items.map((item, index) => <li key={item.id} role="presentation">
      <button
        type="button"
        role="option"
        aria-selected={index === activeIndex}
        onMouseDown={event => {
          event.preventDefault();
          onPick(item);
        }}
      >
        <span className="chat-mention-main">
          <span className="chat-mention-kind">{KIND_LABELS[item.kind]}</span>
          <strong>{item.label}</strong>
        </span>
        <span className="chat-mention-sub">@{item.handle}{item.subtitle && item.subtitle !== item.handle ? ` · ${item.subtitle}` : ""}</span>
      </button>
    </li>)}
  </ul>;
}
