import { expect, test, type Locator, type Page } from "@playwright/test";
import { installSidebarMockApi } from "./helpers/sidebarMockApi";
import { fulfillJson } from "./helpers/detailsMockApi";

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

const HOST_MODELS_FIXTURE = {
  configured: true,
  reachable: true,
  error: null,
  models: [
    {
      id: "mistralai/Timestral-5M",
      family: "timestral",
      label: "Timestral 5M",
      task: "forecast",
      device: "cpu",
      multivariate: false,
      download_bytes: 21_000_000,
      licence: "Modified MIT",
      levels: [0.05, 0.5, 0.95],
      max_context: 2048,
      max_horizon: 128,
      status: "ready",
      progress: 1,
      error: null,
    },
    {
      id: "multivariate/pca-reconstruction",
      family: "multivariate",
      label: "PCA reconstruction",
      task: "score_window",
      device: "cpu",
      multivariate: true,
      download_bytes: 0,
      licence: "MIT",
      levels: [],
      max_context: 2048,
      max_horizon: 1,
      status: "ready",
      progress: 1,
      error: null,
    },
  ],
  components: [
    {
      component: "timestral-forecaster@0.1.0",
      digest: "sha256:1111111111111111111111111111111111111111111111111111111111111111",
      runtime: "remote-forecast",
      card: {
        title: "Timestral forecaster",
        description: "Zero-shot quantile forecaster running on the host model service.",
        role: "model",
        category: "forecaster",
        version: "0.1.0",
        learns: false,
        inputs: [{ name: "x", type: "features", shape: "per-feature", description: "Observed series" }],
        outputs: [
          { name: "score", type: "score", shape: "per-feature", description: "Forecast surprise" },
          { name: "residual", type: "features", shape: "per-feature", description: "Signed residual" },
          { name: "expected", type: "features", shape: "per-feature", description: "Expected value" },
        ],
        settings: [
          { name: "model", description: "Checkpoint", kind: { choice: { options: ["mistralai/Timestral-5M"], default: "mistralai/Timestral-5M" } } },
          { name: "context", description: "Context window", kind: { integer: { min: 16, max: 2048, default: 64 } } },
          { name: "horizon", description: "Lead steps", kind: { integer: { min: 1, max: 128, default: 1 } } },
        ],
      },
    },
    {
      component: "window-scorer@0.1.0",
      digest: "sha256:2222222222222222222222222222222222222222222222222222222222222222",
      runtime: "remote-inference",
      card: {
        title: "Multivariate window scorer",
        description: "Joint multivariate sliding-window anomaly scorer.",
        role: "model",
        category: "window-scorer",
        version: "0.1.0",
        learns: false,
        inputs: [{ name: "x", type: "features", shape: "joint", description: "Synchronised sensor readings" }],
        outputs: [{ name: "score", type: "score", shape: "joint", description: "Joint window anomaly score" }],
        settings: [
          { name: "model", description: "Model", kind: { choice: { options: ["multivariate/pca-reconstruction"], default: "multivariate/pca-reconstruction" } } },
          { name: "context", description: "Window size", kind: { integer: { min: 16, max: 2048, default: 64 } } },
          { name: "stride", description: "Stride", kind: { integer: { min: 1, max: 64, default: 1 } } },
        ],
      },
    },
  ],
};

for (const theme of ["light", "dark"] as const) {
  test(`composer templates and multivariate replay show sensor attributions (${theme})`, async ({ page }, info) => {
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    await installSidebarMockApi(page, { theme });
    const mvRecording = [
      JSON.stringify({
        format: "aberration.recording/1",
        graph: "sha256:mv-demo",
        host: "0.1.0",
        from: 1_700_000_000_000,
        to: 1_700_000_002_000,
        ticks: 3,
        every: 0,
      }),
      JSON.stringify({ time: 1_700_000_000_000, ports: { sensors: [180.1, 2.4], "scorer.score": 0.6 }, attributions: [{ node: "scorer", score: 0.6, feature_scores: [0.3, 0.3] }] }),
      JSON.stringify({ time: 1_700_000_001_000, ports: { sensors: [180.4, 3.3], "scorer.score": 10.0 }, attributions: [{ node: "scorer", score: 10.0, feature_scores: [2.0, 8.0] }] }),
      JSON.stringify({ time: 1_700_000_002_000, ports: { sensors: [180.2, 2.5], "scorer.score": 1.2 }, attributions: [{ node: "scorer", score: 1.2, feature_scores: [0.6, 0.6] }] }),
    ].join("\n");

    await page.route("**/v1/**", async route => {
      const url = new URL(route.request().url());
      const path = url.pathname.replace(/^\/api(?=\/v1\/)/u, "");
      if (path === "/v1/components/host-models") return fulfillJson(route, HOST_MODELS_FIXTURE);
      if (route.request().method() === "POST" && path === "/v1/components/replay-graph") {
        return fulfillJson(route, {
          ticks: 3,
          passed: true,
          failure: null,
          fired_count: 0,
          fired_per_day: 0,
          fired: [],
          dataset_id: null,
          start: "2023-11-14T22:13:20Z",
          end: "2023-11-14T22:13:22Z",
          seconds: 0.042,
          label_evaluation: null,
          peak_attributions: [
            { target: "sensors[1]", score: 8.0, share: 0.8 },
            { target: "sensors[0]", score: 2.0, share: 0.2 },
          ],
          recording: mvRecording,
        });
      }
      return route.fallback();
    });

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/designs?view=graphs");
    const templates = page.getByRole("combobox", { name: "Starter templates" });
    await expect(templates).toBeVisible();
    await expect(templates.locator("option")).toHaveText([
      "Templates…",
      "Timestral forecast monitor",
      "Multivariate correlation monitor",
    ]);
    await templates.selectOption("multivariate-window-scorer");
    await expect(node(page, "scorer")).toContainText("Multivariate window scorer");

    // Name the two readings so attributions show readable labels, then open & replay on server.
    await node(page, "sensors").click();
    const details = page.getByRole("complementary", { name: "Details" });
    const sourceInputs = details.getByLabel("source");
    const entityInputs = details.getByLabel("entity");
    const fieldInputs = details.getByLabel("field");
    await sourceInputs.nth(0).fill("plant");
    await entityInputs.nth(0).fill("oven");
    await fieldInputs.nth(0).fill("temp");
    await sourceInputs.nth(1).fill("plant");
    await entityInputs.nth(1).fill("oven");
    await fieldInputs.nth(1).fill("pressure");

    await page.getByLabel("Recording file").setInputFiles({
      name: "mv.jsonl",
      mimeType: "application/jsonl",
      buffer: Buffer.from(mvRecording),
    });
    await page.getByRole("button", { name: "Replay on server" }).click();

    const replay = page.getByRole("region", { name: "Replay" });
    await expect(replay).toContainText("Replayed on the server in");
    // Lands on tick 2 (highest attribution score) automatically.
    await expect(replay).toContainText("Tick 2 of 3");
    const scrubberAttrs = replay.getByRole("region", { name: "Sensor contributions at this tick" });
    await expect(scrubberAttrs).toBeVisible();
    await expect(scrubberAttrs.locator(".sa-label")).toHaveText(["oven · pressure", "oven · temp"]);
    await expect(scrubberAttrs).toContainText("80%");
    const fillBg = await scrubberAttrs.locator(".sa-bar-fill").first().evaluate(el => getComputedStyle(el).backgroundColor);
    expect(fillBg).not.toBe("rgba(0, 0, 0, 0)");

    await node(page, "scorer").click();
    const stepAttrs = details.getByRole("region", { name: "Step sensor contributions" });
    await expect(stepAttrs).toBeVisible();
    await expect(stepAttrs).toContainText("oven · pressure");
    await page.screenshot({ path: info.outputPath(`composer-mv-replay-${theme}-desktop.png`) });

    await page.setViewportSize({ width: 390, height: 844 });
    await scrubberAttrs.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath(`composer-mv-replay-${theme}-phone.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    expect(errors).toEqual([]);
  });
}
