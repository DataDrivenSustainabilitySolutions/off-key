import { useEffect, useId, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import type { ConversationSummary } from "@/types/api.generated";
import { conversationsApi, onConversationsChanged } from "./api";

const SHOWN = 8;

const STATE_LABELS: Record<ConversationSummary["state"], string> = {
  idle: "",
  waiting: "Waiting",
  working: "Working",
  failed: "Stopped",
};

const conversationHref = (id: string) => `/new/${encodeURIComponent(id)}`;

/** The member's newest design conversations, under New monitor in the sidebar. */
export function RecentConversations({ onNavigate }: { onNavigate?: () => void }) {
  const { can, isAuthenticated } = useAuth();
  const allowed = isAuthenticated && can("manage_monitors");
  const { pathname } = useLocation();
  const heading = useId();
  const [items, setItems] = useState<ConversationSummary[]>();
  useEffect(() => {
    if (!allowed) return;
    let controller = new AbortController();
    const read = () => {
      controller.abort();
      controller = new AbortController();
      const signal = controller.signal;
      void conversationsApi.list(signal).then(found => { if (!signal.aborted) setItems(found); }, () => undefined);
    };
    read();
    const stop = onConversationsChanged(read);
    return () => { stop(); controller.abort(); };
  }, [allowed]);
  if (!allowed || !items?.length) return null;
  return <section className="app-sidebar-category" aria-labelledby={heading}>
    <div className="app-sidebar-heading-row"><h2 id={heading} className="app-sidebar-heading">Recent designs</h2></div>
    <ul className="app-sidebar-items">
      {items.slice(0, SHOWN).map(item => {
        const href = conversationHref(item.id);
        return <li key={item.id}>
          <Link className="app-sidebar-item" to={href} onClick={onNavigate}
            aria-current={pathname === href ? "page" : undefined}>
            <span>{item.title}</span>
            {STATE_LABELS[item.state] && <small>{STATE_LABELS[item.state]}</small>}
          </Link>
        </li>;
      })}
    </ul>
  </section>;
}
