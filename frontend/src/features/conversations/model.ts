import { getApiUrl } from "@/lib/api-config";
import type {
  ConversationSummary,
  DesignPart,
  MessageView,
  TestPart,
} from "@/types/api.generated";

export type Part = MessageView["parts"][number];
type Responder = Pick<ConversationSummary, "responder" | "agent_name" | "state" | "problem">;

/** How soon to look for a reply: quickly while one is due, slowly otherwise. */
export function pollDelay(conversation: Pick<ConversationSummary, "state" | "responder">) {
  if (conversation.state === "working") return 1500;
  if (conversation.state === "waiting") return conversation.responder === "assistant" ? 1500 : 4000;
  return 8000;
}

/** The member waits for a reply and cannot write until the assistant has answered. */
export const isAnswering = (conversation: Pick<ConversationSummary, "state" | "responder">) =>
  conversation.responder === "assistant" && (conversation.state === "waiting" || conversation.state === "working");

export const responderName = (conversation: Pick<ConversationSummary, "responder" | "agent_name">) =>
  conversation.responder === "assistant" ? "Assistant" : conversation.agent_name ?? "A removed agent";

/** What the conversation is doing, in a line under the messages; nothing when it is the member's turn. */
export function stateLine(conversation: Responder): string | undefined {
  const name = responderName(conversation);
  if (conversation.state === "failed") return conversation.problem ?? "The reply could not be written. Send your message again.";
  if (conversation.state === "working") return `${name} is working on it…`;
  if (conversation.state !== "waiting") return;
  if (conversation.responder === "assistant") return `${name} is starting…`;
  if (!conversation.agent_name) return "The agent that answered was removed. Choose another one.";
  return `Waiting for ${name}. It answers once it reads this conversation over MCP.`;
}

function latest<K extends Part["type"]>(messages: MessageView[], type: K) {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const found = messages[index]!.parts.find(part => part.type === type);
    if (found) return { part: found as Extract<Part, { type: K }>, message: messages[index]! };
  }
}

/** The design the canvas shows: the newest one shown in the conversation. */
export const latestDesign = (messages: MessageView[]): { part: DesignPart; message: MessageView } | undefined =>
  latest(messages, "design");

export const latestTest = (messages: MessageView[]): { part: TestPart; message: MessageView } | undefined =>
  latest(messages, "test");

/** Messages read so far with newer ones added, each once, in order. */
export function withNewer(messages: MessageView[], newer: MessageView[]) {
  const known = new Set(messages.map(message => message.id));
  return [...messages, ...newer.filter(message => !known.has(message.id))].sort((a, b) => a.id - b.id);
}

export const lastId = (messages: MessageView[]) => messages[messages.length - 1]?.id;

/** A title for a new conversation, from what the member first wrote. */
export function draftTitle(text: string) {
  const words = text.split(/\s+/).filter(Boolean).join(" ");
  return words.length > 60 ? `${words.slice(0, 59).trimEnd()}…` : words || "New chat";
}

export type Inline = { kind: "text" | "strong" | "code"; text: string };

/** The little Markdown an agent writes inside a paragraph: **bold** and `code`. */
export function inlineMarkdown(text: string): Inline[] {
  const pieces: Inline[] = [];
  const pattern = /\*\*([^*]+)\*\*|`([^`]+)`/g;
  let at = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > at) pieces.push({ kind: "text", text: text.slice(at, match.index) });
    pieces.push(match[1] !== undefined ? { kind: "strong", text: match[1] } : { kind: "code", text: match[2]! });
    at = match.index + match[0].length;
  }
  if (at < text.length) pieces.push({ kind: "text", text: text.slice(at) });
  return pieces;
}

/** Paragraphs and bullet lists of an agent's text. */
export function blocks(text: string): ({ kind: "paragraph"; text: string } | { kind: "list"; items: string[] })[] {
  return text.trim().split(/\n\s*\n/).map(block => {
    const lines = block.split("\n");
    return lines.every(line => /^\s*[-*]\s+/.test(line))
      ? { kind: "list" as const, items: lines.map(line => line.replace(/^\s*[-*]\s+/, "")) }
      : { kind: "paragraph" as const, text: block };
  });
}

/** Where an agent on the member's own computer connects to read and answer conversations. */
export const MCP_ADDRESS = new URL(getApiUrl("/v1/mcp"), window.location.origin).href;

/** Who answers: the server's assistant or an agent key. */
export type Choice = { responder: "assistant" } | { responder: "agent"; agentId: number };

export const sameChoice = (a?: Choice, b?: Choice) => !!a && !!b && a.responder === b.responder
  && (a.responder === "assistant" || (b.responder === "agent" && a.agentId === b.agentId));

type Step = Extract<Part, { type: "steps" }>["steps"][number];

const STEP_WORDS: Record<string, string> = {
  get_access: "Checked what it may do",
  get_system_health: "Checked system health",
  list_devices: "Listed the devices",
  list_readings: "Listed the readings",
  profile_reading: "Profiled",
  get_values: "Read the values of",
  search_components: "Looked up steps",
  get_component: "Read a step",
  list_designs: "Listed designs",
  get_design: "Read a design",
  edit_design: "Changed the design",
  validate_design: "Checked the design",
  test_design: "Tested the design on history",
  get_test: "Read the test result",
  propose_design: "Proposed the design",
  find_alarms: "Read the alarms",
  get_monitor_alarms: "Read a monitor's alarms",
  list_monitors: "Listed the monitors",
  get_monitor: "Read a monitor",
  read_library: "Read the component library",
  get_component_template: "Read the component template",
  write_component: "Wrote and built a component",
  replay_component: "Replayed a component on recorded values",
  replay_graph: "Replayed a component graph on recorded values",
  request_component_review: "Asked for a component review",
  start_component_graph_monitor: "Started a component-graph monitor",
  save_graph: "Saved a component graph",
  list_saved_graphs: "Listed saved graphs",
  get_saved_graph: "Read a saved graph",
  delete_saved_graph: "Deleted a saved graph",
};

/** One step of an agent's work in plain words, with the reading it was about. */
export function stepLine(step: Step, readingLabel?: string): string {
  const words = STEP_WORDS[step.tool] ?? step.tool.replace(/_/gu, " ").replace(/^./u, (first: string) => first.toUpperCase());
  const about = step.reading_id ? ` ${readingLabel ?? step.reading_id}` : "";
  return `${words}${about}${step.failed ? " (failed)" : ""}`;
}
