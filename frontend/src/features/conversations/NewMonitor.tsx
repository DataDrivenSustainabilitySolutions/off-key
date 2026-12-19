import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { ArrowUp, Bot, ChevronDown, Terminal } from "lucide-react";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useAuth } from "@/auth/AuthContext";
import { getErrorMessage } from "@/lib/errors";
import type { AssistantStatus, ConversationAgent, ConversationView, MessageView } from "@/types/api.generated";
import { conversationsApi, conversationsChanged } from "./api";
import { ConnectAgent } from "./ConnectAgent";
import { DesignCanvas, TestSummary } from "./DesignCanvas";
import { MessageParts } from "./MessageParts";
import { draftTitle, isAnswering, sameChoice, type Choice, lastId, latestDesign, latestTest, pollDelay, responderName, stateLine, withNewer } from "./model";
import "./conversations.css";

const STARTERS = [
  "Tell me when a temperature drifts slowly, not just when it jumps.",
  "Watch the main meter's power for unusual peaks.",
  "Find readings that stopped changing.",
];

/** Who answers a conversation, as the agent picker names it. */
const choiceOf = (conversation: ConversationView): Choice | undefined => conversation.responder === "assistant"
  ? { responder: "assistant" }
  : conversation.agent_id != null ? { responder: "agent", agentId: conversation.agent_id } : undefined;

function useResponders() {
  const [assistant, setAssistant] = useState<AssistantStatus>();
  const [agents, setAgents] = useState<ConversationAgent[]>();
  useEffect(() => {
    const controller = new AbortController();
    void conversationsApi.assistant(controller.signal).then(setAssistant, reason => {
      if (!controller.signal.aborted) setAssistant({ available: false, model: null, reason: getErrorMessage(reason) });
    });
    void conversationsApi.agents(controller.signal).then(setAgents, () => { if (!controller.signal.aborted) setAgents([]); });
    return () => controller.abort();
  }, []);
  return { assistant, agents };
}

/** The conversation, read once and then followed while the page is open. */
function useConversation(id?: string) {
  const [state, setState] = useState<{ id: string; conversation?: ConversationView; error?: string }>();
  const current = state?.id === id ? state : undefined;
  const conversation = current?.conversation;
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    void conversationsApi.read(id, undefined, controller.signal).then(
      found => setState({ id, conversation: found }),
      reason => { if (!controller.signal.aborted) setState({ id, error: getErrorMessage(reason) }); },
    );
    return () => controller.abort();
  }, [id]);
  const [tick, setTick] = useState(0);
  // A change made here, such as a message sent, outdates any read already under way.
  const [revision, setRevision] = useState(0);
  const [lost, setLost] = useState<{ id: string; error: string }>();
  const after = conversation ? lastId(conversation.messages) : undefined;
  const status = conversation?.state;
  const responder = conversation?.responder;
  const stopped = !!lost && lost.id === id;
  useEffect(() => {
    if (!id || !status || !responder || stopped) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void conversationsApi.read(id, after, controller.signal).then(newer => {
        if (controller.signal.aborted) return;
        setState(previous => previous?.id === id && previous.conversation ? {
          id, conversation: { ...newer, messages: withNewer(previous.conversation.messages, newer.messages) },
        } : previous);
        if (newer.state !== status) conversationsChanged();
        setTick(value => value + 1);
      }, reason => { if (!controller.signal.aborted) setLost({ id, error: getErrorMessage(reason) }); });
    }, pollDelay({ state: status, responder }));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [id, after, status, responder, tick, revision, stopped]);
  const update = (change: (conversation: ConversationView) => ConversationView) => {
    setRevision(value => value + 1);
    setState(previous => previous && previous.id === id && previous.conversation
      ? { id: previous.id, conversation: change(previous.conversation) } : previous);
  };
  return {
    conversation, error: current?.error, loading: !!id && !current, update,
    lost: lost && lost.id === id ? lost.error : undefined,
  };
}

function Message({ message, ...rest }: { message: MessageView } & Omit<Parameters<typeof MessageParts>[0], "message">) {
  const mine = message.author === "member";
  return <li className={mine ? "nm-message nm-message-member" : "nm-message nm-message-agent"}>
    {!mine && <span className="nm-author"><Bot size={14} aria-hidden="true" />{message.author_name}</span>}
    <div className="nm-message-body"><MessageParts message={message} {...rest} /></div>
  </li>;
}

/** New monitor: the member says what to watch, an agent designs and tests it, and the member starts it. */
export function NewMonitor() {
  const { conversationId } = useParams();
  const navigate = useNavigate();
  const { can } = useAuth();
  const { assistant, agents } = useResponders();
  const { conversation, error, loading, update, lost } = useConversation(conversationId);
  const [picked, setPicked] = useState<Choice>();
  const [connecting, setConnecting] = useState(false);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const [shown, setShown] = useState<number>();
  const [pane, setPane] = useState<"chat" | "canvas">("chat");
  const list = useRef<HTMLOListElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  useDocumentTitle(conversation?.title ?? "New monitor");

  const fallback: Choice | undefined = assistant?.available ? { responder: "assistant" }
    : agents?.[0] ? { responder: "agent", agentId: agents[0].id } : undefined;
  const choice = conversation ? choiceOf(conversation) : picked ?? fallback;
  const messages = useMemo(() => conversation?.messages ?? [], [conversation?.messages]);
  const design = useMemo(() => {
    const chosen = messages.find(message => message.id === shown)?.parts.find(part => part.type === "design");
    return chosen && shown !== undefined ? { part: chosen, message: shown } : (() => {
      const found = latestDesign(messages);
      return found && { part: found.part, message: found.message.id };
    })();
  }, [messages, shown]);
  const test = useMemo(() => latestTest(messages)?.part, [messages]);
  const answering = !!conversation && isAnswering(conversation);
  // On a conversation's own page, nothing is sent until it has been read.
  const canWrite = !!choice && !answering && !sending && (!conversationId || !!conversation);
  const status = conversation && stateLine(conversation);
  const count = messages.length;
  useEffect(() => { list.current?.lastElementChild?.scrollIntoView?.({ block: "end" }); }, [count, status]);

  if (!can("manage_monitors")) return <main className="nm-page nm-page-empty" aria-label="New monitor">
    <h1>New monitor</h1><p>Designing monitors needs the “Manage monitors” permission. Ask a member who manages members.</p>
  </main>;

  const choose = async (next: Choice) => {
    if (!conversation) { setPicked(next); return; }
    if (sameChoice(next, choiceOf(conversation))) return;
    try {
      const changed = await conversationsApi.update(conversation.id, next.responder === "assistant"
        ? { responder: "assistant" } : { responder: "agent", agent_id: next.agentId });
      update(previous => ({ ...changed, messages: previous.messages }));
      conversationsChanged();
    } catch (reason) { setSendError(getErrorMessage(reason)); }
  };

  const send = async (said: string, fromField = true) => {
    const words = said.trim();
    if (!words || !choice || !canWrite) return;
    setSending(true);
    setSendError("");
    const message = { parts: [{ type: "text" as const, text: words }] };
    try {
      if (!conversation) {
        const created = await conversationsApi.create({
          title: draftTitle(words), message,
          ...(choice.responder === "assistant" ? { responder: "assistant" } : { responder: "agent", agent_id: choice.agentId }),
        });
        conversationsChanged();
        if (fromField) setText("");
        navigate(`/new/${encodeURIComponent(created.id)}`, { replace: true });
      } else {
        const posted = await conversationsApi.post(conversation.id, message);
        update(previous => ({ ...previous, state: "waiting", problem: null, messages: withNewer(previous.messages, [posted]) }));
        if (fromField) setText("");
      }
    } catch (reason) {
      setSendError(getErrorMessage(reason));
    } finally {
      setSending(false);
      field.current?.focus();
    }
  };
  const submit = (event: FormEvent) => { event.preventDefault(); void send(text); };
  const keys = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send(text); }
  };
  const who = conversation ? responderName(conversation)
    : choice?.responder === "assistant" ? "Assistant"
    : agents?.find(agent => choice?.responder === "agent" && agent.id === choice.agentId)?.name;
  const hasCanvas = !!design || !!test;

  return <main className="nm-page" aria-label="New monitor" data-pane={pane}>
    <div className="nm-panes" role="group" aria-label="Show">
      <button type="button" aria-pressed={pane === "chat"} onClick={() => setPane("chat")}>Conversation</button>
      <button type="button" aria-pressed={pane === "canvas"} onClick={() => setPane("canvas")}>Design</button>
    </div>
    <section className="nm-chat" aria-label="Conversation">
      <header className="nm-head">
        <h1>{conversation?.title ?? "New monitor"}</h1>
      </header>
      {error ? <p className="nm-error" role="alert">{error}</p>
        : loading ? <p className="nm-muted" role="status">Opening the conversation…</p>
        : !conversation ? <div className="nm-intro">
          <p>Say what you want watched, in your own words. The agent looks at your readings, designs a pipeline, tests it on
            recorded history and hands it to you to start.</p>
          <ul className="nm-starters" aria-label="Examples">{STARTERS.map(starter => <li key={starter}>
            <button type="button" className="nm-choice" onClick={() => { setText(starter); field.current?.focus(); }}>{starter}</button>
          </li>)}</ul>
        </div>
        : <ol ref={list} className="nm-messages" aria-label="Messages" role="log">
          {messages.map((message, index) => <Message key={message.id} message={message} designMessage={design?.message}
            canChoose={canWrite && index === messages.length - 1} onChoose={option => void send(option, false)}
            onShowDesign={found => { setShown(found.id); setPane("canvas"); }} />)}
        </ol>}
      {lost && <p className="nm-status nm-status-failed" role="alert">New messages could not be read: {lost} Reload the page to try again.</p>}
      {status && <p className={conversation?.state === "failed" ? "nm-status nm-status-failed" : "nm-status"}
        role="status">{status}</p>}
      <form className="nm-composer" onSubmit={submit} aria-label="Write to the agent">
        <label className="ex-sr-only" htmlFor="nm-field">Message</label>
        <textarea id="nm-field" ref={field} value={text} rows={2} maxLength={20000}
          placeholder={conversation ? "Reply, or point to another reading…" : "What should the monitor watch?"}
          onChange={event => setText(event.target.value)} onKeyDown={keys} />
        <div className="nm-composer-row">
          <button type="button" className="nm-responder" onClick={() => setConnecting(true)}
            aria-label={who ? `Answered by ${who}. Choose who answers` : "Choose who answers"}>
            {choice?.responder === "agent" ? <Terminal size={14} aria-hidden="true" /> : <Bot size={14} aria-hidden="true" />}
            <span>{who ?? (assistant && agents ? "Choose who answers" : "Checking agents…")}</span>
            <ChevronDown size={14} aria-hidden="true" />
          </button>
          <button type="submit" className="nm-send" disabled={!canWrite || !text.trim()} aria-label="Send">
            <ArrowUp size={16} aria-hidden="true" />
          </button>
        </div>
        {sendError && <p className="nm-error" role="alert">{sendError}</p>}
        {!choice && assistant && agents && <p className="nm-muted">No agent can answer yet.{" "}
          <button type="button" className="nm-inline-link" onClick={() => setConnecting(true)}>See how to connect one</button></p>}
      </form>
    </section>
    <aside className="nm-side" aria-label="Design and test">
      {hasCanvas ? <>
        {design && <DesignCanvas part={design.part} />}
        {test && <TestSummary part={test} />}
      </> : <div className="nm-side-empty">
        <p>The design appears here once the agent shows one, with its test on history below it.</p>
      </div>}
    </aside>
    <ConnectAgent open={connecting} assistant={assistant} agents={agents} chosen={choice}
      onChoose={next => void choose(next)} onClose={() => setConnecting(false)} />
  </main>;
}
