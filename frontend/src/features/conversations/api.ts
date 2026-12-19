import { apiUtils } from "@/lib/api-client";
import type {
  AssistantStatus,
  ConversationAgent,
  ConversationCreate,
  ConversationSummary,
  ConversationUpdate,
  ConversationView,
  MessageCreate,
  MessageView,
} from "@/types/api.generated";

const base = "/v1/conversations";
const item = (id: string) => `${base}/${encodeURIComponent(id)}`;

/** Conversations in which a member works out a monitor with an agent. */
export const conversationsApi = {
  assistant: (signal?: AbortSignal) => apiUtils.get<AssistantStatus>(`${base}/assistant`, { signal }),
  agents: (signal?: AbortSignal) => apiUtils.get<ConversationAgent[]>(`${base}/agents`, { signal }),
  list: (signal?: AbortSignal) => apiUtils.get<ConversationSummary[]>(base, { signal }),
  create: (change: ConversationCreate) => apiUtils.post<ConversationView>(base, change),
  read: (id: string, after?: number, signal?: AbortSignal) =>
    apiUtils.get<ConversationView>(item(id), { signal, params: after === undefined ? undefined : { after } }),
  post: (id: string, message: MessageCreate) => apiUtils.post<MessageView>(`${item(id)}/messages`, message),
  update: (id: string, change: ConversationUpdate) => apiUtils.patch<ConversationView>(item(id), change),
  remove: (id: string) => apiUtils.delete<void>(item(id)),
};

const CHANGED = "aberration:conversations-changed";

/** Tell every list of conversations, such as the sidebar's, to read them again. */
export const conversationsChanged = () => window.dispatchEvent(new Event(CHANGED));

export function onConversationsChanged(listener: () => void) {
  window.addEventListener(CHANGED, listener);
  return () => window.removeEventListener(CHANGED, listener);
}
