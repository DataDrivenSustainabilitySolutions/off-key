import { expect, test, type Locator, type Page } from "@playwright/test";
import { installSidebarMockApi } from "./helpers/sidebarMockApi";

const node = (page: Page, id: string) => page.locator(`.react-flow__node[data-id="${id}"]`);
const handle = (page: Page, id: string, handleId: string) => node(page, id).locator(`.react-flow__handle[data-handleid="${handleId}"]`);
const wires = (page: Page) => page.locator(".react-flow__edge");

async function drag(page: Page, from: Locator, to: Locator) {
  const start = await from.boundingBox();
  const end = await to.boundingBox();
  if (!start || !end) throw new Error("A port is not on screen.");
  await page.mouse.move(start.x + start.width / 2, start.y + start.height / 2);
  await page.mouse.down();
  await page.mouse.move(end.x + end.width / 2, end.y + end.height / 2, { steps: 8 });
  await page.mouse.up();
}

for (const theme of ["light", "dark"] as const) {
  test(`the graph composer draws typed ports and refuses wires that do not fit (${theme})`, async ({ page }, info) => {
    await installSidebarMockApi(page, { theme });
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/designs?view=graphs");
    const composer = page.getByRole("region", { name: "Graph composer" });
    await expect(composer).toBeVisible();
    await expect(node(page, "smooth")).toContainText("Rolling mean");
    await expect(composer.locator(".cp-wire-label", { hasText: "3 features" })).toHaveCount(2);
    await expect(composer.locator(".cp-wire-label", { hasText: "1 value" })).toHaveCount(2);
    await expect(node(page, "drift").locator(".cp-agent-mark")).toBeVisible();
    await expect(wires(page)).toHaveCount(4);
    await page.screenshot({ path: info.outputPath(`composer-${theme}-desktop.png`) });

    // A score does not fit a features port, so the wire is not drawn.
    await drag(page, handle(page, "strange", "out:score"), handle(page, "spike", "in:x"));
    await expect(wires(page)).toHaveCount(4);

    await node(page, "drift").click();
    const details = page.getByRole("complementary", { name: "Details" });
    await expect(details.getByRole("heading", { name: "CUSUM drift" })).toBeVisible();
    await expect(details).toContainText("Agent: Trial agent 2");
    await expect(details).toContainText("0.1.0");
    await expect(details.getByText("components/agent/cusum-drift/src/lib.rs")).toBeVisible();
    await expect(details.getByRole("spinbutton", { name: "warm up" })).toHaveValue("120");
    await page.screenshot({ path: info.outputPath(`card-${theme}-desktop.png`) });

    // A new rolling mean on the exhaust reading gets one value per tick.
    await page.getByRole("navigation", { name: "Component library" }).getByRole("button", { name: /Rolling mean/ }).click();
    await details.getByRole("button", { name: "Add to graph" }).click();
    await expect(node(page, "rolling-mean")).toBeVisible();
    await drag(page, handle(page, "exhaust", "out:exhaust"), handle(page, "rolling-mean", "in:x"));
    await expect(wires(page)).toHaveCount(5);
    await expect(page.getByRole("status").filter({ hasText: "graph is complete" })).toBeVisible();

    // A chosen wire goes with the Delete key; the step's inputs can be wired again from its panel.
    await page.locator(`.react-flow__edge[data-id='${JSON.stringify(["exhaust", "rolling-mean.x"])}']`).click({ force: true });
    await page.keyboard.press("Delete");
    await expect(wires(page)).toHaveCount(4);
    await node(page, "rolling-mean").click();
    const fed = details.getByRole("combobox", { name: /fed by/ });
    await expect(fed.locator("option")).toHaveText(["Nothing yet", "zones", "exhaust", "smooth.mean"]);
    await fed.selectOption("zones");
    await expect(wires(page)).toHaveCount(5);
    await expect(composer.locator(".cp-wire-label", { hasText: "3 features" })).toHaveCount(3);

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/designs?view=graphs");
    await expect(node(page, "smooth")).toBeVisible();
    await page.locator(".cp-canvas").scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath(`composer-${theme}-phone.png`) });
    await node(page, "drift").click();
    await details.getByRole("heading", { name: "CUSUM drift" }).scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath(`card-${theme}-phone.png`) });
  });
}

for (const theme of ["light", "dark"] as const) {
  test(`the replay scrubber shows each port's value and where events fire (${theme})`, async ({ page }, info) => {
    await installSidebarMockApi(page, { theme });
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/designs?view=graphs");
    await page.getByRole("button", { name: "Replay example" }).click();
    const replay = page.getByRole("region", { name: "Replay" });
    // It opens at the first tick where something fired.
    await expect(replay).toContainText("Tick 556 of 1000");
    await expect(node(page, "spike").locator(".cp-node")).toHaveClass(/is-fired/);
    await expect(node(page, "spike").locator(".cp-port--output")).toContainText("– · fired · –");
    await expect(node(page, "drift").locator(".cp-node")).not.toHaveClass(/is-fired/);
    await node(page, "spike").click();
    const details = page.getByRole("complementary", { name: "Details" });
    await expect(details.getByRole("region", { name: "At this tick" })).toContainText("Feature 2: fired, x = 183.857 is 4.96 standard deviations");
    await page.screenshot({ path: info.outputPath(`replay-${theme}-desktop.png`) });
    await page.getByRole("button", { name: "Next event" }).click();
    await expect(replay).toContainText("Tick 593 of 1000");
    await expect(node(page, "drift").locator(".cp-node")).toHaveClass(/is-fired/);
    await expect(node(page, "drift").locator(".cp-port.is-fired")).toContainText("fired");

    await page.getByRole("slider", { name: "Tick" }).fill("0");
    await expect(replay).toContainText("Tick 1 of 1000");
    await expect(node(page, "smooth").locator(".cp-port--input")).toContainText("179.6 · 184.1 · 188.3");
    await expect(node(page, "smooth").locator(".cp-port--output")).toContainText("– · – · –");

    // Play stops at the last tick and stays stopped when stepping back.
    await page.getByRole("slider", { name: "Tick" }).fill("997");
    await replay.getByRole("button", { name: "Play" }).click();
    await expect(replay).toContainText("Tick 1000 of 1000");
    await expect(replay.getByRole("button", { name: "Play" })).toBeDisabled();
    await replay.getByRole("button", { name: "Previous tick" }).click();
    await expect(replay).toContainText("Tick 999 of 1000");
    await expect(replay.getByRole("button", { name: "Play" })).toBeEnabled();
    await page.getByRole("slider", { name: "Tick" }).fill("0");

    // A file that is not a recording says which line is at fault and keeps the replay open.
    await page.getByLabel("Recording file").setInputFiles({ name: "broken.jsonl", mimeType: "application/jsonl",
      buffer: Buffer.from('{"format": "aberration.recording/1"}\n') });
    await expect(page.getByRole("alert")).toContainText("lacks its graph, host, from, to, ticks or every");
    await expect(replay).toContainText("Tick 1 of 1000");

    // Editing the graph keeps the replay, but says it was made for another version.
    await details.getByRole("spinbutton", { name: "threshold" }).fill("5");
    await expect(replay).toContainText("made for another version of this graph");

    // The changed graph replays here, through the same WebAssembly the server runs.
    await page.getByRole("button", { name: "Replay in the browser" }).click();
    await expect(replay).toContainText("Replayed in this browser in");
    await expect(replay).not.toContainText("made for another version of this graph");
    await expect(replay).toContainText("Tick 593 of 1000");
    await expect(replay).toContainText("38 ticks where something fired");
    await page.screenshot({ path: info.outputPath(`browser-replay-${theme}-desktop.png`) });

    await page.setViewportSize({ width: 390, height: 844 });
    await replay.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath(`replay-${theme}-phone.png`) });
  });
}
