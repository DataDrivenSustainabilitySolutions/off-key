import { mkdir } from "node:fs/promises";
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { fulfillJson } from "./helpers/detailsMockApi";
import { expectDialogFits, expectNoHorizontalScroll } from "./helpers/layout";
import { installSidebarMockApi } from "./helpers/sidebarMockApi";
import fixture from "./helpers/conversation-design.json" with { type: "json" };

// Route-mocked: the conversation and everything it shows come from the routes below.
test.use({ storageState: { cookies: [], origins: [] }, contextOptions: { reducedMotion: "reduce" } });

const AT = "2026-12-18T10:00:00Z";
const summary = (id: string, title: string, state: string) => ({
  id, title, responder: "assistant", agent_id: null, agent_name: "Aberration assistant", state, problem: null, created_at: AT, updated_at: AT,
});
const text = (value: string) => ({ type: "text", text: value });

const CONVERSATION = {
  ...summary("c1", "Boiler flow drift", "idle"),
  messages: [
    { id: 1, author: "member", author_name: "operator@example.test", created_at: AT, parts: [
      text("Watch the boiler flow temperature. Tell me when it drifts. The dips every night are the setback and are normal."),
    ] },
    { id: 2, author: "agent", author_name: "Aberration assistant", created_at: AT, parts: [
      { type: "steps", steps: [
        { tool: "profile_reading", reading_id: "flow", failed: false },
        { tool: "search_components", failed: false },
        { tool: "edit_design", failed: false },
        { tool: "test_design", failed: false },
      ] },
      text("I read 7 days of the boiler flow and found the nightly dip, from 01:00 to 05:00.\n\nI built a design that learns from the recent lags, so the dip is expected, and tested it on the same week: **2 alarms**, both on the afternoon the pump stopped."),
      { type: "readings", reading_ids: ["flow", "return"] },
      { type: "design", name: "Boiler flow drift", definition: fixture.design.definition, layout: fixture.design.layout, bindings: { value: "flow" } },
      { type: "test", run_id: "run-1" },
    ] },
    { id: 3, author: "member", author_name: "operator@example.test", created_at: AT, parts: [text("Good. Hand it over.")] },
    { id: 4, author: "agent", author_name: "Aberration assistant", created_at: AT, parts: [
      text("It is ready. You start it; I can't."),
      { type: "proposal", proposal_id: "p1" },
      { type: "choices", question: "Anything else?", options: ["Fewer alarms", "Ignore weekends", "Explain the alarms"] },
    ] },
  ],
};

const QUESTION = {
  ...summary("c4", "Anything odd today?", "idle"),
  messages: [
    { id: 1, author: "member", author_name: "operator@example.test", created_at: AT, parts: [
      text("Anything odd today that did not raise an alarm?"), { type: "readings", reading_ids: ["flow", "return"] },
    ] },
    { id: 2, author: "agent", author_name: "Aberration assistant", created_at: AT, parts: [
      { type: "steps", steps: [
        { tool: "find_alarms", failed: false },
        { tool: "get_values", reading_id: "flow", failed: false },
        { tool: "get_values", reading_id: "return", failed: false },
      ] },
      text("No alarms today. One thing stands out: the **return temperature** sat 4 °C above its usual level from 14:00 to 16:00, while the flow stayed normal.\n\n- That pattern fits the pump running slower.\n- It ended on its own at 16:05."),
      { type: "readings", reading_ids: ["return"] },
      { type: "choices", question: "Should I watch for this?", options: ["Watch it", "Not now"] },
    ] },
  ],
};

const SOURCE = `use aberration_guest::prelude::*;

/// Fires when the mean of the last window rises past the threshold.
pub struct SlowDrift { window: usize, threshold: f64, seen: Vec<f64> }

component!(SlowDrift);`;
const DAY = 24 * 3600_000;
const START = Date.parse("2026-12-11T10:00:00Z");
const buckets = (count: number, value: (index: number) => number) =>
  Array.from({ length: count }, (_, index) => [START + index * (7 * DAY / count), value(index) - 0.6, value(index) + 0.6]);
const flow = (index: number) => 62 + 3 * Math.sin(index / 6) + (index > 220 ? (index - 220) * 0.12 : 0);
const COMPONENT = {
  id: "sha256:8f1c", name: "slow-drift", version: 2, stage: "tested", title: "Slow drift", role: "rule", build_state: "built",
  written_by: "agent", author_name: "Aberration assistant", parent_id: "sha256:77aa", wasm_digest: "sha256:4d2e", created_at: AT,
  source: SOURCE, build_log: null, build_seconds: 0.61, conversation_id: "c5", diff: null, versions: [], replays: [], promotions: [], reviewed_for: [],
  card: {
    title: "Slow drift", role: "rule", category: "rules", version: "0.2.0",
    description: "Fires when the mean of the last window rises more than the threshold above the mean before it.",
    inputs: [{ name: "flow", type: "value", shape: "per-feature", description: "The reading to watch" }],
    outputs: [{ name: "drift", type: "event", shape: "joint", description: "When the mean crept up" }],
    settings: [
      { name: "window", description: "Ticks in each mean", kind: { integer: { min: 2, max: 500, default: 36 } } },
      { name: "threshold", description: "Rise that counts, in the reading's unit", kind: { number: { min: 0, max: 50, default: 2.5 } } },
    ],
  },
};
const REPLAY = {
  id: "r1", component_id: "sha256:8f1c", bindings: { flow: "flow" }, settings: { window: 36, threshold: 2.5 },
  start: "2026-12-11T10:00:00Z", end: "2026-12-18T10:00:00Z", ticks: 2016, passed: true, failure: null, seconds: 0.08,
  requested_by: "Aberration assistant", created_at: AT,
  summary: {
    fired: [0, 1, 2, 3, 4, 5].map(step => ({ time: START + (252 + step * 6) * (7 * DAY / 300), port: "drift", reason: "mean rose 2.7 K over the window", strength: 0.7 })),
    fired_count: 9, outputs: {},
    inputs: { flow: buckets(300, flow) },
    fuel: { median: 3153, p99: 7519, max: 8120, budget: 1_000_000,
      series: Array.from({ length: 300 }, (_, index) => [START + index * (7 * DAY / 300), 3000 + (index % 12) * 260 + (index % 97 === 0 ? 4800 : 0)]) },
  },
};
const COMPONENT_CHAT = {
  ...summary("c5", "Write a slow drift rule", "idle"),
  messages: [
    { id: 1, author: "member", author_name: "operator@example.test", created_at: AT, parts: [
      text("Write me a rule that fires when the boiler flow mean creeps up over a few hours."),
    ] },
    { id: 2, author: "agent", author_name: "Aberration assistant", created_at: AT, parts: [
      { type: "steps", steps: [
        { tool: "get_component_template", failed: false },
        { tool: "write_component", failed: true },
        { tool: "write_component", failed: false },
        { tool: "replay_component", reading_id: "flow", failed: false },
      ] },
      text("I wrote **slow-drift**. The first version did not compile; the second builds in 0.6 s. On the last 7 days it fired 9 times, all on the afternoon the flow crept up. A tick burns at most 8,120 fuel."),
      { type: "component", component_id: "sha256:8f1c" },
      { type: "replay", component_id: "sha256:8f1c", replay_id: "r1" },
    ] },
  ],
};

async function installConversations(page: Page, theme: "light" | "dark") {
  await installSidebarMockApi(page, { theme });
  await page.route("**/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api(?=\/v1\/)/u, "");
    if (request.method() !== "GET") return route.fallback();
    if (path === "/v1/conversations/assistant") return fulfillJson(route, { available: true, model: "claude-opus-5-5", reason: null });
    if (path === "/v1/conversations/agents") return fulfillJson(route, [{ id: 10, name: "Claude Code" }]);
    if (path === "/v1/conversations") return fulfillJson(route, [
      summary("c4", "Anything odd today?", "idle"), summary("c1", "Boiler flow drift", "idle"), summary("c2", "Main meter power", "working"),
    ]);
    if (path === "/v1/conversations/c4") return fulfillJson(route, new URL(request.url()).searchParams.has("after")
      ? { ...QUESTION, messages: [] } : QUESTION);
    if (path === "/v1/conversations/c1") return fulfillJson(route, new URL(request.url()).searchParams.has("after")
      ? { ...CONVERSATION, messages: [] } : CONVERSATION);
    if (path === "/v1/conversations/c5") return fulfillJson(route, new URL(request.url()).searchParams.has("after")
      ? { ...COMPONENT_CHAT, messages: [] } : COMPONENT_CHAT);
    if (path === "/v1/components/sha256%3A8f1c" || path === "/v1/components/sha256:8f1c") return fulfillJson(route, COMPONENT);
    if (/^\/v1\/components\/sha256(%3A|:)8f1c\/replays\/r1$/u.test(path)) return fulfillJson(route, REPLAY);
    if (path === "/v1/pipeline-components") return fulfillJson(route, fixture.catalog);
    if (path === "/v1/pipeline-proposals/p1") return fulfillJson(route, {
      id: "p1", name: "Boiler flow drift", status: "open", definition: fixture.design.definition, layout: fixture.design.layout,
    });
    if (path === "/v1/dojo/runs/run-1") return fulfillJson(route, {
      id: "run-1", dataset_id: "d1", name: "Boiler flow drift on 7 days", status: "succeeded", alarm_count: 2,
    });
    return route.fallback();
  });
}

async function capture(page: Page, testInfo: TestInfo, name: string) {
  await page.screenshot({ path: testInfo.outputPath(`${name}.png`), animations: "disabled" });
  const directory = process.env.SIDEBAR_SCREENSHOT_DIR;
  if (directory) {
    await mkdir(directory, { recursive: true });
    await page.screenshot({ path: `${directory}/${name}.png`, animations: "disabled" });
  }
}

for (const theme of ["light", "dark"] as const) {
  test(`a design conversation shows its parts beside the design, in ${theme}`, async ({ page }, testInfo) => {
    await installConversations(page, theme);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/chat/c1");
    const recent = page.getByRole("region", { name: "Chats" });
    await expect(recent.getByRole("link", { name: "Boiler flow drift" })).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("link", { name: "Boiler flow temperature" })).toHaveAttribute("href", "/sources?reading=flow");
    await expect(page.getByRole("region", { name: "Design" }).locator(".react-flow__node")).toHaveCount(6);
    await expect(page.getByRole("region", { name: "Test" }).getByText("Boiler flow drift on 7 days")).toBeVisible();
    await expect(page.getByRole("link", { name: /Review and start/ })).toHaveAttribute("href", "/?create=monitoring&proposal=p1");
    await expectNoHorizontalScroll(page);
    await capture(page, testInfo, `chat-${theme}`);

    await page.getByRole("button", { name: "Answered by Assistant. Choose who answers" }).click();
    const dialog = page.getByRole("dialog", { name: "Choose who answers" });
    await expect(dialog.getByRole("button", { name: /Sign in with Claude/ })).toBeDisabled();
    await expectDialogFits(dialog);
    await capture(page, testInfo, `chat-connect-${theme}`);
  });

  test(`a question about the data reads in one column, with its steps, in ${theme}`, async ({ page }, testInfo) => {
    await installConversations(page, theme);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/chat/c4");
    await expect(page.getByRole("main", { name: "Chat" })).toHaveAttribute("data-canvas", "false");
    await expect(page.getByRole("complementary", { name: "Design and test" })).toHaveCount(0);
    await page.getByText("3 steps").click();
    await expect(page.getByText("Read the values of Boiler return temperature")).toBeVisible();
    await expectNoHorizontalScroll(page);
    await capture(page, testInfo, `chat-question-${theme}`);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByRole("group", { name: "Show" })).toHaveCount(0);
    await expectNoHorizontalScroll(page);
    await capture(page, testInfo, `chat-question-phone-${theme}`);
  });

  test(`a design conversation reads on a phone, in ${theme}`, async ({ page }, testInfo) => {
    await installConversations(page, theme);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/chat/c1");
    await expect(page.getByRole("region", { name: "Proposal" })).toBeVisible();
    await expectNoHorizontalScroll(page);
    await capture(page, testInfo, `chat-phone-${theme}`);
    await page.getByRole("button", { name: "Design", exact: true }).click();
    await expect(page.getByRole("region", { name: "Design" }).locator(".react-flow__node")).toHaveCount(6);
    await expectNoHorizontalScroll(page);
    await capture(page, testInfo, `chat-phone-canvas-${theme}`);
  });
}

for (const theme of ["light", "dark"] as const) {
  test(`a component the agent wrote shows its card and its replay, in ${theme}`, async ({ page }, testInfo) => {
    await installConversations(page, theme);
    await page.setViewportSize({ width: 1440, height: 1400 });
    await page.goto("/chat/c5");
    const card = page.getByRole("region", { name: "Component: Slow drift" });
    await expect(card).toBeVisible();
    await expect(card.getByText("Written by an agent (Aberration assistant)")).toBeVisible();
    await card.getByText("Source (src/lib.rs)").click();
    await expect(card.getByText("component!(SlowDrift);")).toBeVisible();
    const replay = page.getByRole("region", { name: "Replay of Slow drift" });
    await expect(replay.getByText("It fired 9 times.")).toBeVisible();
    await expect(replay.getByText(/Fuel per tick: median 3,153/u)).toBeVisible();
    await expect(replay.locator("canvas")).toHaveCount(2);
    await expectNoHorizontalScroll(page);
    await capture(page, testInfo, `chat-component-${theme}`);
    await replay.getByText(/Fuel per tick/u).scrollIntoViewIfNeeded();
    await capture(page, testInfo, `chat-replay-${theme}`);
    await page.setViewportSize({ width: 390, height: 844 });
    await expectNoHorizontalScroll(page);
    await replay.scrollIntoViewIfNeeded();
    await capture(page, testInfo, `chat-component-phone-${theme}`);
  });
}

test("a new conversation starts from the member's own words", async ({ page }, testInfo) => {
  await installConversations(page, "light");
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.getByRole("link", { name: "New chat" }).click();
  await expect(page).toHaveURL(/\/chat$/u);
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
  await page.getByRole("button", { name: /drifts slowly/ }).click();
  await expect(page.getByRole("textbox", { name: "Message" })).toHaveValue(/drifts slowly/u);
  await capture(page, testInfo, "chat-empty-light");
});
