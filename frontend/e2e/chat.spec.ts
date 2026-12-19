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
