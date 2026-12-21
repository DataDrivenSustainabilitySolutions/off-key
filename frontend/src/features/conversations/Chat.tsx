import { useContext, useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowUp, Bot, ChevronDown, Terminal } from "lucide-react";
import { FeedContext } from "@/domain/monitoring/useMonitoringServices";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useAuth } from "@/auth/AuthContext";
import { getErrorMessage } from "@/lib/errors";
import type {
  AssistantStatus,
  ConversationAgent,
  ConversationView,
  LibraryComponentSummary,
  MessageView,
  SavedGraphSummary,
} from "@/types/api.generated";
import type { DatasetSummary } from "@/types/dojo.generated";
import { composerApi } from "../composer/api";
import { dojoApi } from "../dojo/api";
import { useOptionalCatalogue } from "../workspace/catalogue-context";
import { conversationsApi, conversationsChanged, libraryApi } from "./api";
import { ConnectAgent } from "./ConnectAgent";
import { DesignCanvas, TestSummary } from "./DesignCanvas";
import { MentionPicker } from "./MentionPicker";
import {
  applyMention,
  buildMentionItems,
  filterMentions,
  findActiveMention,
  mergeReferences,
  parseInitialReferences,
  referencedEntities,
  referencedReadingIds,
  type MentionItem,
} from "./mentions";
import { CHAT_READINGS } from "../workspace/application-navigation";
import { MessageParts, Readings, References } from "./MessageParts";
import { draftTitle, isAnswering, sameChoice, type Choice, lastId, latestDesign, latestTest, pollDelay, responderName, stateLine, withNewer } from "./model";
import "./conversations.css";

const COMPOSER_HREF = "/designs";
/** The longest reading id a message part takes. */
const READING_ID_LENGTH = 200;

const STARTERS = [
  "What happened today that didn't raise an alarm?",
  "Which readings stopped changing this week?",
  "Tell me when a temperature drifts slowly, not just when it jumps.",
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

function useMentionTargets(enabled: boolean, canUseDojo: boolean) {
  const catalogue = useOptionalCatalogue();
  const feed = useContext(FeedContext);
  const [components, setComponents] = useState<LibraryComponentSummary[]>([]);
  const [graphs, setGraphs] = useState<SavedGraphSummary[]>([]);
  const [datasets, setDatasets] = useState<DatasetSummary[]>([]);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    void libraryApi?.list?.(controller.signal)
      ?.then(loaded => { if (!controller.signal.aborted && Array.isArray(loaded)) setComponents(loaded); })
      .catch(() => { /* Mention suggestions degrade to catalogue readings if library listing fails. */ });
    void composerApi?.listSavedGraphs?.({ signal: controller.signal })
      ?.then(loaded => { if (!controller.signal.aborted && Array.isArray(loaded)) setGraphs(loaded); })
      .catch(() => { /* Saved graphs are optional for mention suggestions. */ });
    if (canUseDojo) {
      void dojoApi?.datasets?.({ limit: 50 }, controller.signal)
        ?.then(page => { if (!controller.signal.aborted && Array.isArray(page?.items)) setDatasets(page.items); })
        .catch(() => { /* Datasets are optional for mention suggestions. */ });
    }
    return () => controller.abort();
  }, [enabled, canUseDojo]);
  const doc = catalogue?.document;
  return useMemo(() => buildMentionItems({
    monitors: feed?.services,
    components,
    graphs,
    datasets,
    devices: doc?.devices.map(item => ({ id: item.id, label: item.label })),
    groups: doc?.groups.map(item => ({ id: item.id, label: item.label })),
    brokers: doc?.brokers.map(item => ({ id: item.id, label: item.label })),
    readings: doc?.readings.map(item => ({ id: item.id, label: item.label })),
  }), [feed?.services, components, graphs, datasets, doc]);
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
  const [visible, setVisible] = useState(() => typeof document === "undefined" ? true : !document.hidden);
  useEffect(() => {
    const onVisibility = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, []);
  const after = conversation ? lastId(conversation.messages) : undefined;
  const status = conversation?.state;
  const responder = conversation?.responder;
  const stopped = !!lost && lost.id === id;
  useEffect(() => {
    if (!id || !status || !responder || stopped || !visible) return;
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
  }, [id, after, status, responder, tick, revision, stopped, visible]);
  const update = (change: (conversation: ConversationView) => ConversationView) => {
    setRevision(value => value + 1);
    setState(previous => previous && previous.id === id && previous.conversation
      ? { id: previous.id, conversation: change(previous.conversation) } : previous);
  };
  const retry = () => {
    setLost(undefined);
    setTick(value => value + 1);
  };
  return {
    conversation, error: current?.error, loading: !!id && !current, update, retry,
    lost: lost && lost.id === id ? lost.error : undefined,
  };
}

function Message({ message, ...rest }: { message: MessageView } & Omit<Parameters<typeof MessageParts>[0], "message">) {
  const mine = message.author === "member";
  return <li className={mine ? "chat-message chat-message-member" : "chat-message chat-message-agent"}>
    {!mine && <span className="chat-author"><Bot size={14} aria-hidden="true" />{message.author_name}</span>}
    <div className="chat-message-body"><MessageParts message={message} {...rest} /></div>
  </li>;
}

/** A chat with an agent that reads the same sources, readings and alarms as the member, and designs, tests and proposes monitors. */
export function Chat() {
  const { conversationId } = useParams();
  const [params] = useSearchParams();
  const about = useMemo(() => [...new Set(params.getAll("reading").filter(id => id.length > 0 && id.length <= READING_ID_LENGTH))].slice(0, CHAT_READINGS), [params]);
  const aboutRefs = useMemo(() => parseInitialReferences(params), [params]);
  const navigate = useNavigate();
  const { can } = useAuth();
  const mayDesign = can("manage_monitors");
  const canUseDojo = can("use_dojo");
  const { assistant, agents } = useResponders();
  const mentionItems = useMentionTargets(mayDesign, canUseDojo);
  const { conversation, error, loading, update, retry, lost } = useConversation(conversationId);
  const [picked, setPicked] = useState<Choice>();
  const [connecting, setConnecting] = useState(false);
  const [text, setText] = useState("");
  const [cursor, setCursor] = useState(0);
  const [mentionIndex, setMentionIndex] = useState(0);
  const [dismissedAt, setDismissedAt] = useState<number>();
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const [shown, setShown] = useState<number>();
  const [pane, setPane] = useState<"chat" | "canvas">("chat");
  const list = useRef<HTMLOListElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  useDocumentTitle(conversation?.title ?? "New chat");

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

  const activeMention = useMemo(() => findActiveMention(text, cursor), [text, cursor]);
  const suggestions = useMemo(() => {
    if (!activeMention || dismissedAt === activeMention.start) return [];
    return filterMentions(mentionItems, activeMention.query);
  }, [activeMention, dismissedAt, mentionItems]);
  const highlightedMention = suggestions.length ? Math.min(mentionIndex, suggestions.length - 1) : 0;

  if (!mayDesign) return <main className="chat-page chat-page-empty" aria-label="Chat">
    <h1>New chat</h1><p>Chatting with an agent needs the “Manage monitors” permission. Ask a member who manages members.</p>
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

  const pickMention = (item: MentionItem) => {
    if (!activeMention) return;
    const applied = applyMention(text, activeMention, item);
    setText(applied.text);
    setCursor(applied.cursor);
    setMentionIndex(0);
    setDismissedAt(undefined);
    requestAnimationFrame(() => {
      field.current?.focus();
      field.current?.setSelectionRange(applied.cursor, applied.cursor);
    });
  };

  const send = async (said: string, fromField = true) => {
    const words = said.trim();
    if (!words || !choice || !canWrite) return;
    setSending(true);
    setSendError("");
    const mentionedReadings = referencedReadingIds(words, mentionItems, CHAT_READINGS);
    const attachedReadings = [...new Set([
      ...(!conversation ? about : []),
      ...mentionedReadings,
    ])].slice(0, CHAT_READINGS);
    const mentionedRefs = referencedEntities(words, mentionItems);
    const attachedRefs = mergeReferences(!conversation ? aboutRefs : [], mentionedRefs);
    const message = { parts: [
      { type: "text" as const, text: words },
      ...(attachedReadings.length ? [{ type: "readings" as const, reading_ids: attachedReadings }] : []),
      ...(attachedRefs.length ? [{ type: "references" as const, references: attachedRefs }] : []),
    ] };
    try {
      if (!conversation) {
        const created = await conversationsApi.create({
          title: draftTitle(words), message,
          ...(choice.responder === "assistant" ? { responder: "assistant" } : { responder: "agent", agent_id: choice.agentId }),
        });
        conversationsChanged();
        if (fromField) { setText(""); setCursor(0); }
        navigate(`/chat/${encodeURIComponent(created.id)}`, { replace: true });
      } else {
        const posted = await conversationsApi.post(conversation.id, message);
        update(previous => ({ ...previous, state: "waiting", problem: null, messages: withNewer(previous.messages, [posted]) }));
        if (fromField) { setText(""); setCursor(0); }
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
    if (suggestions.length > 0) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setMentionIndex(index => (index + 1) % suggestions.length);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        setMentionIndex(index => (index - 1 + suggestions.length) % suggestions.length);
        return;
      }
      if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey && !event.nativeEvent.isComposing) {
        event.preventDefault();
        const chosen = suggestions[highlightedMention];
        if (chosen) pickMention(chosen);
        return;
      }
      if (event.key === "Escape" && activeMention) {
        event.preventDefault();
        setDismissedAt(activeMention.start);
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send(text); }
  };
  const who = conversation ? responderName(conversation)
    : choice?.responder === "assistant" ? "Assistant"
    : agents?.find(agent => choice?.responder === "agent" && agent.id === choice.agentId)?.name;
  const hasCanvas = !!design || !!test;

  return <main className="chat-page" aria-label="Chat" data-pane={pane} data-canvas={hasCanvas}>
    {hasCanvas && <div className="chat-panes" role="group" aria-label="Show">
      <button type="button" aria-pressed={pane === "chat"} onClick={() => setPane("chat")}>Conversation</button>
      <button type="button" aria-pressed={pane === "canvas"} onClick={() => setPane("canvas")}>Design</button>
    </div>}
    <section className="chat-thread" aria-label="Conversation">
      <header className="chat-head">
        <h1>{conversation?.title ?? "New chat"}</h1>
      </header>
      {error ? <p className="chat-error" role="alert">{error}</p>
        : loading ? <p className="chat-muted" role="status">Opening the conversation…</p>
        : !conversation ? <div className="chat-intro">
          {(about.length > 0 || aboutRefs.length > 0) && <div className="chat-about">
            <span>About</span>
            {about.length > 0 && <Readings ids={about} />}
            {aboutRefs.length > 0 && <References items={aboutRefs} />}
          </div>}
          <p>Ask about your sources, readings and alarms, or say what you want watched. The agent reads the same recorded
            data you see. When you want a monitor, it designs one, tests it on history and hands it to you to start.</p>
          <ul className="chat-starters" aria-label="Examples">{STARTERS.map(starter => <li key={starter}>
            <button type="button" className="chat-choice" onClick={() => { setText(starter); setCursor(starter.length); field.current?.focus(); }}>{starter}</button>
          </li>)}</ul>
          <p className="chat-muted">Prefer to wire it yourself? <Link className="chat-inline-link" to={COMPOSER_HREF}>Open the composer</Link></p>
        </div>
        : <ol ref={list} className="chat-messages" aria-label="Messages" role="log">
          {messages.map((message, index) => <Message key={message.id} message={message} designMessage={design?.message}
            canChoose={canWrite && index === messages.length - 1} onChoose={option => void send(option, false)}
            onShowDesign={found => { setShown(found.id); setPane("canvas"); }} />)}
        </ol>}
      {lost && <div className="chat-status chat-status-failed chat-error-row" role="alert">
        <span>New messages could not be read: {lost}</span>
        <button type="button" className="chat-inline-link" onClick={retry}>Retry</button>
      </div>}
      {status && <p className={conversation?.state === "failed" ? "chat-status chat-status-failed" : "chat-status"}
        role="status">{status}</p>}
      <form className="chat-composer" onSubmit={submit} aria-label="Write to the agent">
        <MentionPicker items={suggestions} activeIndex={highlightedMention} onPick={pickMention} />
        <label className="ex-sr-only" htmlFor="chat-field">Message</label>
        <textarea id="chat-field" ref={field} value={text} rows={2} maxLength={20000}
          placeholder={conversation ? "Reply… (type @ to mention monitors, datasets, graphs, components, or @health)" : "Ask anything about your data, or type @ to mention monitors, datasets, graphs, components, or @health…"}
          onChange={event => {
            setText(event.target.value);
            setCursor(event.target.selectionStart ?? event.target.value.length);
            setMentionIndex(0);
            setDismissedAt(undefined);
          }}
          onClick={event => setCursor(event.currentTarget.selectionStart ?? text.length)}
          onKeyUp={event => setCursor(event.currentTarget.selectionStart ?? text.length)}
          onKeyDown={keys} />
        <div className="chat-composer-row">
          <button type="button" className="chat-responder" onClick={() => setConnecting(true)}
            aria-label={who ? `Answered by ${who}. Choose who answers` : "Choose who answers"}>
            {choice?.responder === "agent" ? <Terminal size={14} aria-hidden="true" /> : <Bot size={14} aria-hidden="true" />}
            <span>{who ?? (assistant && agents ? "Choose who answers" : "Checking agents…")}</span>
            <ChevronDown size={14} aria-hidden="true" />
          </button>
          <button type="submit" className="chat-send" disabled={!canWrite || !text.trim()} aria-label="Send">
            <ArrowUp size={16} aria-hidden="true" />
          </button>
        </div>
        {sendError && <p className="chat-error" role="alert">{sendError}</p>}
        {!choice && assistant && agents && <p className="chat-muted">No agent can answer yet.{" "}
          <button type="button" className="chat-inline-link" onClick={() => setConnecting(true)}>See how to connect one</button></p>}
      </form>
    </section>
    {hasCanvas && <aside className="chat-side" aria-label="Design and test">
      {design && <DesignCanvas part={design.part} />}
      {test && <TestSummary part={test} />}
    </aside>}
    <ConnectAgent open={connecting} assistant={assistant} agents={agents} chosen={choice}
      onChoose={next => void choose(next)} onClose={() => setConnecting(false)} />
  </main>;
}
