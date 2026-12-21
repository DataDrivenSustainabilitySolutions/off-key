import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConversationView, MessageView } from "@/types/api.generated";
import { blocks, draftTitle, inlineMarkdown, latestDesign, stateLine, stepLine, withNewer } from "@/features/conversations/model";

const { api, auth, library, composer } = vi.hoisted(() => ({
  api: {
    assistant: vi.fn(), agents: vi.fn(), list: vi.fn(), create: vi.fn(), read: vi.fn(),
    post: vi.fn(), update: vi.fn(), remove: vi.fn(),
  },
  library: { list: vi.fn() },
  composer: { listSavedGraphs: vi.fn(), loadLiveLibraryEntries: vi.fn(async () => []) },
  auth: { can: ((permission: string) => permission === "manage_monitors") as (permission: string) => boolean },
}));
vi.mock("@/features/conversations/api", () => ({
  conversationsApi: api,
  libraryApi: library,
  conversationsChanged: vi.fn(),
  onConversationsChanged: () => () => undefined,
}));
vi.mock("@/features/composer/api", async importOriginal => {
  const actual = await importOriginal<typeof import("@/features/composer/api")>();
  return { ...actual, composerApi: { ...actual.composerApi, ...composer } };
});
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ ...auth, isGuest: false }) }));
vi.mock("@/features/dojo/api", () => ({
  dojoApi: {
    run: vi.fn(async (id: string) => ({ id, name: "Test of boiler", status: "succeeded", alarm_count: 2 })),
    datasets: vi.fn(async () => ({ items: [{ id: "d1", name: "Pump trips", series_count: 2, point_count: 240 }], next_offset: null })),
  },
}));

const { Chat } = await import("@/features/conversations/Chat");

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

function visit(path = "/chat") {
  return render(<MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/chat" element={<Chat />} />
      <Route path="/chat/:conversationId" element={<Chat />} />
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
  library.list.mockResolvedValue([]);
  composer.listSavedGraphs.mockResolvedValue([]);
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

  it("says each step of an agent's work in plain words", () => {
    expect(stepLine({ tool: "profile_reading", reading_id: "pump/flow", failed: false }, "Pump flow")).toBe("Profiled Pump flow");
    expect(stepLine({ tool: "find_alarms", failed: false })).toBe("Read the alarms");
    expect(stepLine({ tool: "get_monitor", failed: true })).toBe("Read a monitor (failed)");
    expect(stepLine({ tool: "replay_graph", failed: false })).toBe("Replayed a component graph on recorded values");
    expect(stepLine({ tool: "get_system_health", failed: false })).toBe("Checked system health");
    expect(stepLine({ tool: "new_tool", failed: false })).toBe("New tool");
  });
});

describe("Chat", () => {
  it("starts a conversation with the assistant from the first message and links composer to /designs", async () => {
    api.create.mockResolvedValue(conversation({ id: "c9" }));
    visit();
    expect(await screen.findByRole("button", { name: "Answered by Assistant. Choose who answers" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open the composer" }).getAttribute("href")).toBe("/designs");
    fireEvent.click(screen.getByRole("button", { name: /drifts slowly/ }));
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith({
      title: "Tell me when a temperature drifts slowly, not just when it…",
      responder: "assistant",
      message: { parts: [{ type: "text", text: "Tell me when a temperature drifts slowly, not just when it jumps." }] },
    }));
    await waitFor(() => expect(screen.getByRole("status", { name: "Location" }).textContent).toBe("/chat/c9"));
  });

  it("autocompletes @-mentions across components, datasets, and health and attaches structured references on send", async () => {
    library.list.mockResolvedValue([{
      id: "sha256:abc", name: "slow-drift", version: 2, stage: "reviewed", title: "Slow drift",
      role: "rule", build_state: "built", written_by: "agent", author_name: "Claude", parent_id: null,
      wasm_digest: "sha256:wasm", created_at: "2026-12-18T10:00:00Z",
    }]);
    composer.listSavedGraphs.mockResolvedValue([{
      id: "g1", name: "Oven guard", updated_at: "2026-12-18T10:00:00Z", created_at: "2026-12-18T10:00:00Z",
    }]);
    api.create.mockResolvedValue(conversation({ id: "c10" }));
    visit("/chat?monitor=mon-42&label=Oven+watch");
    await screen.findByRole("button", { name: "Answered by Assistant. Choose who answers" });
    expect(within(screen.getByRole("list", { name: "References" })).getByRole("link", { name: "Oven watch" }).getAttribute("href"))
      .toBe("/?service=mon-42");

    const textbox = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    fireEvent.change(textbox, { target: { value: "Reuse @slow", selectionStart: 11 } });
    const listbox = await screen.findByRole("listbox", { name: "Mention an item in the workspace" });
    expect(within(listbox).getByRole("option", { name: /Slow drift/ })).toBeTruthy();
    fireEvent.keyDown(textbox, { key: "Enter" });
    expect(textbox.value).toBe("Reuse @slow-drift ");
    expect(api.create).not.toHaveBeenCalled();

    // Category prefix filtering (@ds:) narrows to Dojo datasets.
    fireEvent.change(textbox, { target: { value: "Reuse @slow-drift on @ds:pump", selectionStart: 29 } });
    const dsList = await screen.findByRole("listbox", { name: "Mention an item in the workspace" });
    expect(within(dsList).getByRole("option", { name: /Pump trips/ })).toBeTruthy();
    fireEvent.keyDown(textbox, { key: "Enter" });
    expect(textbox.value).toBe("Reuse @slow-drift on @pump-trips ");

    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith(expect.objectContaining({
      message: {
        parts: [
          { type: "text", text: "Reuse @slow-drift on @pump-trips" },
          {
            type: "references",
            references: [
              { kind: "monitor", id: "mon-42", label: "Oven watch" },
              { kind: "component", id: "sha256:abc", label: "Slow drift" },
              { kind: "dataset", id: "d1", label: "Pump trips" },
            ],
          },
        ],
      },
    })));
  });

  it("starts about the readings the member came from, without a design pane", async () => {
    api.create.mockResolvedValue(conversation({ id: "c9" }));
    visit(`/chat?reading=pump%2Fflow&reading=pump%2Fflow&reading=pump%2Fpower&reading=${"x".repeat(201)}`);
    const page = await screen.findByRole("main", { name: "Chat" });
    expect(page.getAttribute("data-canvas")).toBe("false");
    expect(screen.queryByRole("complementary", { name: "Design and test" })).toBeNull();
    expect(within(screen.getByRole("list", { name: "Readings" })).getAllByRole("link").map(link => link.textContent))
      .toEqual(["pump/flow", "pump/power"]);
    await screen.findByRole("button", { name: "Answered by Assistant. Choose who answers" });
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), { target: { value: "Anything odd today?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith(expect.objectContaining({
      message: { parts: [
        { type: "text", text: "Anything odd today?" },
        { type: "readings", reading_ids: ["pump/flow", "pump/power"] },
      ] },
    })));
  });

  it("folds what the agent did above its answer", async () => {
    api.read.mockResolvedValue(conversation({ messages: [
      message(1, "member", [{ type: "text", text: "How did today go?" }]),
      message(2, "agent", [
        { type: "steps", steps: [{ tool: "find_alarms", failed: false }, { tool: "get_values", reading_id: "pump/flow", failed: false }] },
        { type: "text", text: "Quiet: no alarms." },
      ]),
    ] }));
    visit("/chat/c1");
    const steps = (await screen.findByText("2 steps")).closest("details")!;
    expect(within(steps).getAllByRole("listitem").map(item => item.textContent)).toEqual(["Read the alarms", "Read the values of pump/flow"]);
    expect(screen.queryByRole("complementary", { name: "Design and test" })).toBeNull();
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
    visit("/chat/c1");
    expect(await screen.findByRole("heading", { name: "Watch the boiler" })).toBeTruthy();
    expect(screen.getByText("two").tagName).toBe("STRONG");
    expect(screen.getByRole("link", { name: "plant-b/supply_temp" }).getAttribute("href")).toBe("/sources?reading=plant-b%2Fsupply_temp");
    expect(screen.getByRole("button", { name: /Boiler watch · 1 step/ }).getAttribute("aria-pressed")).toBe("true");
    expect(await screen.findByRole("region", { name: "Design" })).toBeTruthy();
    expect(await screen.findByRole("region", { name: "Test" })).toBeTruthy();
    const handoff = await screen.findByRole("region", { name: "Proposal" });
    expect(within(handoff).getByRole("link", { name: /Open Designs/ }).getAttribute("href")).toBe("/designs");
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), { target: { value: "Also the return" } });
    fireEvent.click(within(screen.getByRole("group", { name: "Which reading?" })).getByRole("button", { name: "Supply" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("c1", { parts: [{ type: "text", text: "Supply" }] }));
    // A tapped answer leaves what the member was writing.
    expect((screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement).value).toBe("Also the return");
  });

  it("answers only the newest question, and sends nothing before the conversation is read", async () => {
    let release: (value: ConversationView) => void = () => undefined;
    api.read.mockImplementationOnce(() => new Promise<ConversationView>(resolve => { release = resolve; }));
    visit("/chat/c1");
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
    visit("/chat/c1");
    expect(await screen.findByText("Assistant is working on it…")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getAllByRole("button", { name: "Supply" }).every(button => (button as HTMLButtonElement).disabled)).toBe(true);
  });

  it("renders an inline graph card without opening the legacy side canvas", async () => {
    api.read.mockResolvedValue(conversation({
      messages: [
        message(1, "member", [{ type: "text", text: "Build an oven monitor" }]),
        message(2, "agent", [
          { type: "text", text: "Here is the multi-step oven monitor." },
          {
            type: "graph",
            saved_graph_id: "g-oven",
            name: "Oven watch",
            graph: {
              format: "aberration.graph/1",
              title: "Oven watch",
              inputs: [{ id: "temp", reading: { source: "s", entity: "oven", field: "temp" } }],
              nodes: [{ id: "high", component: "zscore-rule@0.1.0", settings: { size: 30, threshold: 4, direction: "both" } }],
              wires: [{ from: "temp", to: "high.x" }],
            },
            replay: { ticks: 500, passed: true, fired_count: 1 },
          },
        ]),
      ],
    }));
    visit("/chat/c1");
    expect(await screen.findByRole("heading", { name: "Oven watch" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Inspect Oven watch interactively" })).toBeTruthy();
    expect(screen.getByRole("link", { name: /Edit in Designs/ }).getAttribute("href")).toBe("/designs?saved=g-oven");
    expect(screen.queryByRole("complementary", { name: "Design and test" })).toBeNull();
  });

  it("asks for the permission to design monitors", async () => {
    auth.can = () => false;
    visit();
    expect(await screen.findByText(/needs the “Manage monitors” permission/)).toBeTruthy();
  });
});
