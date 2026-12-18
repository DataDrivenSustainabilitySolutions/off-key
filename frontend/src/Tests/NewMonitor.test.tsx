import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConversationView, MessageView } from "@/types/api.generated";
import { blocks, draftTitle, inlineMarkdown, latestDesign, stateLine, withNewer } from "@/features/conversations/model";

const { api, auth } = vi.hoisted(() => ({
  api: {
    assistant: vi.fn(), agents: vi.fn(), list: vi.fn(), create: vi.fn(), read: vi.fn(),
    post: vi.fn(), update: vi.fn(), remove: vi.fn(),
  },
  auth: { can: ((permission: string) => permission === "manage_monitors") as (permission: string) => boolean },
}));
vi.mock("@/features/conversations/api", () => ({
  conversationsApi: api,
  conversationsChanged: vi.fn(),
  onConversationsChanged: () => () => undefined,
}));
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ ...auth, isGuest: false }) }));
vi.mock("@/features/pipelines/api", () => ({
  pipelinesApi: {
    catalog: vi.fn(async () => ({ components: [] })),
    proposal: vi.fn(async (id: string) => ({ id, name: "Boiler supply drift", status: "open" })),
  },
}));
vi.mock("@/features/dojo/api", () => ({ dojoApi: { run: vi.fn(async (id: string) => ({ id, name: "Test of boiler", status: "succeeded", alarm_count: 2 })) } }));
vi.mock("@/features/pipelines/PipelineCanvas", () => ({ default: () => <div>Canvas with the design</div> }));

const { NewMonitor } = await import("@/features/conversations/NewMonitor");

const message = (id: number, author: MessageView["author"], parts: MessageView["parts"]): MessageView =>
  ({ id, author, author_name: author === "member" ? "m@example.test" : "Aberration assistant", parts, created_at: "2026-12-18T10:00:00Z" });
const design = { type: "design" as const, name: "Boiler watch",
  definition: { nodes: [{ id: "a", component_id: "x" }], edges: [], input_slots: [] },
  layout: { nodes: { a: { x: 0, y: 0 } } } };

function conversation(changes: Partial<ConversationView> = {}): ConversationView {
  return {
    id: "c1", title: "Watch the boiler", responder: "assistant", agent_id: null, agent_name: "Aberration assistant",
    state: "idle", problem: null, created_at: "2026-12-18T10:00:00Z", updated_at: "2026-12-18T10:00:00Z",
    messages: [
      message(1, "member", [{ type: "text", text: "Watch the boiler supply temperature." }]),
      message(2, "agent", [
        { type: "text", text: "I found **two** readings. Which one?" },
        { type: "readings", reading_ids: ["plant-b/supply_temp"] },
        design,
        { type: "test", run_id: "run-1" },
        { type: "proposal", proposal_id: "p1" },
        { type: "choices", question: "Which reading?", options: ["Supply", "Return"] },
      ]),
    ],
    ...changes,
  };
}

function Where() {
  const location = useLocation();
  return <output aria-label="Location">{location.pathname}{location.search}</output>;
}

function visit(path = "/new") {
  return render(<MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/new" element={<NewMonitor />} />
      <Route path="/new/:conversationId" element={<NewMonitor />} />
      <Route path="*" element={null} />
    </Routes>
    <Where />
  </MemoryRouter>);
}

beforeEach(() => {
  vi.clearAllMocks();
  auth.can = (permission: string) => permission === "manage_monitors" || permission === "use_dojo";
  api.assistant.mockResolvedValue({ available: true, model: "claude-opus-5-5", reason: null });
  api.agents.mockResolvedValue([{ id: 10, name: "Claude Code" }]);
  api.read.mockImplementation(async () => conversation());
});

describe("the conversation model", () => {
  it("says what the conversation waits for", () => {
    const base = { responder: "agent" as const, agent_name: "Claude Code", problem: null };
    expect(stateLine({ ...base, state: "idle" })).toBeUndefined();
    expect(stateLine({ ...base, state: "waiting" })).toBe("Waiting for Claude Code. It answers once it reads this conversation over MCP.");
    expect(stateLine({ ...base, state: "failed", problem: "The key was refused." })).toBe("The key was refused.");
    expect(stateLine({ ...base, responder: "assistant", state: "working" })).toBe("Assistant is working on it…");
  });

  it("keeps each message once, in order, and finds the newest design", () => {
    const one = message(1, "member", [{ type: "text", text: "a" }]);
    const two = message(2, "agent", [design]);
    expect(withNewer([one, two], [two, message(3, "member", [{ type: "text", text: "b" }])]).map(item => item.id)).toEqual([1, 2, 3]);
    expect(latestDesign([one, two])?.message.id).toBe(2);
  });

  it("reads the little Markdown agents write", () => {
    expect(inlineMarkdown("Found **two** in `plant-b`")).toEqual([
      { kind: "text", text: "Found " }, { kind: "strong", text: "two" },
      { kind: "text", text: " in " }, { kind: "code", text: "plant-b" },
    ]);
    expect(blocks("First.\n\n- one\n- two")).toEqual([
      { kind: "paragraph", text: "First." }, { kind: "list", items: ["one", "two"] },
    ]);
    expect(draftTitle("  Watch   the pump  ")).toBe("Watch the pump");
  });
});

describe("New monitor", () => {
  it("starts a conversation with the assistant from the first message", async () => {
    api.create.mockResolvedValue(conversation({ id: "c9" }));
    visit();
    expect(await screen.findByRole("button", { name: "Answered by Assistant. Choose who answers" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /drifts slowly/ }));
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith({
      title: "Tell me when a temperature drifts slowly, not just when it…",
      responder: "assistant",
      message: { parts: [{ type: "text", text: "Tell me when a temperature drifts slowly, not just when it jumps." }] },
    }));
    expect((await screen.findByRole("status", { name: "Location" })).textContent).toBe("/new/c9");
  });

  it("offers an agent key when the server has no assistant, and says why", async () => {
    api.assistant.mockResolvedValue({ available: false, model: null, reason: "No Anthropic API key is set on the server." });
    visit();
    fireEvent.click(await screen.findByRole("button", { name: "Answered by Claude Code. Choose who answers" }));
    const dialog = await screen.findByRole("dialog", { name: "Choose who answers" });
    const hosted = within(dialog).getByRole("button", { name: /Assistant/ }) as HTMLButtonElement;
    expect(hosted.disabled).toBe(true);
    expect(hosted.textContent).toContain("No Anthropic API key is set on the server.");
    expect(within(dialog).getByRole("button", { name: /Claude Code/ }).getAttribute("aria-pressed")).toBe("true");
    expect((within(dialog).getByRole("button", { name: /Log in with ChatGPT/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows what a reply carries and hands the proposal to the member", async () => {
    api.post.mockResolvedValue(message(3, "member", [{ type: "text", text: "Supply" }]));
    visit("/new/c1");
    expect(await screen.findByRole("heading", { name: "Watch the boiler" })).toBeTruthy();
    expect(screen.getByText("two").tagName).toBe("STRONG");
    expect(screen.getByRole("link", { name: "plant-b/supply_temp" }).getAttribute("href")).toBe("/sources?reading=plant-b%2Fsupply_temp");
    expect(screen.getByRole("button", { name: /Boiler watch · 1 step/ }).getAttribute("aria-pressed")).toBe("true");
    expect(await screen.findByText("Canvas with the design")).toBeTruthy();
    expect(await screen.findByText("Test of boiler")).toBeTruthy();
    const handoff = await screen.findByRole("region", { name: "Proposal" });
    expect(await within(handoff).findByRole("heading", { name: "Boiler supply drift" })).toBeTruthy();
    expect(within(handoff).getByRole("link", { name: /Review and start/ }).getAttribute("href")).toBe("/?create=monitoring&proposal=p1");
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), { target: { value: "Also the return" } });
    fireEvent.click(within(screen.getByRole("group", { name: "Which reading?" })).getByRole("button", { name: "Supply" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("c1", { parts: [{ type: "text", text: "Supply" }] }));
    // A tapped answer leaves what the member was writing.
    expect((screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement).value).toBe("Also the return");
  });

  it("answers only the newest question, and sends nothing before the conversation is read", async () => {
    let release: (value: ConversationView) => void = () => undefined;
    api.read.mockImplementationOnce(() => new Promise<ConversationView>(resolve => { release = resolve; }));
    visit("/new/c1");
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), { target: { value: "Hello" } });
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    const later = conversation();
    later.messages.push(message(3, "agent", [{ type: "text", text: "Anything else?" }]));
    release(later);
    const old = await screen.findByRole("group", { name: "Which reading?" });
    expect(within(old).getAllByRole("button").every(button => (button as HTMLButtonElement).disabled)).toBe(true);
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(false);
    expect(api.create).not.toHaveBeenCalled();
  });

  it("waits while the assistant answers and says when it stopped", async () => {
    api.read.mockImplementation(async () => conversation({ state: "working" }));
    visit("/new/c1");
    expect(await screen.findByText("Assistant is working on it…")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getAllByRole("button", { name: "Supply" }).every(button => (button as HTMLButtonElement).disabled)).toBe(true);
  });

  it("asks for the permission to design monitors", async () => {
    auth.can = () => false;
    visit();
    expect(await screen.findByText(/needs the “Manage monitors” permission/)).toBeTruthy();
  });
});
