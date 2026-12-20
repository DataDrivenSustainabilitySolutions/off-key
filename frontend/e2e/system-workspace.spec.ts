import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";
import { connectAsync, type MqttClient } from "mqtt";
import type { SystemSnapshot } from "../src/types/system";
import { addTestCharger, removeTestCharger, waitForCollectionReady } from "./helpers/collection";
import { openCatalogueSettings, setAppearance } from "./helpers/appearance";
import { accessToken } from "./helpers/auth";
import { expectNoHorizontalScroll } from "./helpers/layout";

test.setTimeout(300_000);
// A missing UI control should fail with a trace before the enclosing CI step
// times out; infrastructure readiness keeps its explicit, longer assertions.
test.use({ locale: "en-US", actionTimeout: 30_000 });

test("records only an opted-in reading and restores its history in the mobile workspace", async ({ page, playwright }, testInfo) => {
  const deviceId = randomUUID();
  const localId = `ui-${randomUUID()}`;
  const keys = ["temperature", "current", "voltage"];
  const api = await playwright.request.newContext({
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:5173", timeout: 120_000,
  });
  let token: string | null = null;
  let publisher: MqttClient | undefined;
  try {
    await page.goto("/");
    const workspaces = page.getByRole("navigation", { name: "Workspace", exact: true });
    await expect(workspaces.getByRole("link", { name: "Monitoring", exact: true })).toHaveAttribute("aria-current", "page");
    await expect(workspaces.getByRole("link", { name: "Sources", exact: true })).toBeVisible();
    await workspaces.getByRole("link", { name: "Reporting", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Reporting", exact: true })).toBeVisible();
    await expect(workspaces.getByRole("link", { name: "Reporting", exact: true })).toHaveAttribute("aria-current", "page");
    await page.getByRole("button", { name: "Account menu", exact: true }).click();
    await expect(page.getByRole("menuitem", { name: "Monitoring", exact: true })).toHaveCount(0);
    await expect(page.getByRole("menuitem", { name: "Entities", exact: true })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 390, height: 844 });
    // Phones open the same sidebar as a drawer, which closes once a workspace is chosen.
    await page.getByRole("button", { name: "Show sidebar", exact: true }).click();
    await workspaces.getByRole("link", { name: "Monitoring", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "Navigation", exact: true })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Monitoring", exact: true })).toBeVisible();
    await page.setViewportSize({ width: 1280, height: 720 });
    token = await accessToken(page);
    expect(token).toBeTruthy();
    const headers = { Authorization: `Bearer ${token}` };
    // Start from a generic catalogue with every fixture reading Off.
    await addTestCharger(api, token!, deviceId, localId, keys, { mode: "off", interval_seconds: 10 });
    const readSystem = async (): Promise<SystemSnapshot> => {
      const response = await api.get("/api/v1/catalogue", { headers });
      expect(response.ok(), await response.text()).toBeTruthy();
      return response.json();
    };
    const initial = await readSystem();
    const stream = initial.document.readings.find(item => item.topic === `tests/${localId}/temperature`)!;
    expect(initial.runtime.bindings?.[stream.id]?.policy.mode).toBe("off");

    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: "Show sidebar", exact: true }).click();
    await workspaces.getByRole("link", { name: "Sources", exact: true }).click();
    await expect(page.getByRole("main", { name: "Sources workspace", exact: true })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await openCatalogueSettings(page);
    await expect(page.getByRole("button", { name: "Import JSON", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Export JSON", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Close settings", exact: true }).click();
    await page.keyboard.press("ControlOrMeta+k");
    await page.getByRole("searchbox", { name: "Search catalogue", exact: true }).fill(`${deviceId} temperature`);
    await page.getByRole("button", { name: "temperature, preview", exact: true }).click();
    const preview = page.getByRole("region", { name: "Reading preview", exact: true });
    await expect(preview).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await preview.getByRole("tab", { name: "Recording", exact: true }).click();
    const collection = preview.getByRole("region", { name: "Recording configuration", exact: true });
    expect((await readSystem()).runtime.bindings?.[stream.id]?.policy.mode).toBe("off");
    // Choosing a rate saves it at once; there is no separate apply step.
    await collection.getByLabel("Seconds between samples", { exact: true }).fill("1");
    expect((await readSystem()).runtime.collection_revision).toBe(initial.runtime.collection_revision);
    await collection.getByRole("radio", { name: /^At intervals/ }).check();
    await expect(collection.getByText("Every 1 s", { exact: true })).toBeVisible({ timeout: 120_000 });
    const applied = await readSystem();
    expect(keys.map(key => {
      const reading = applied.document.readings.find(item => item.topic === `tests/${localId}/${key}`)!;
      return applied.runtime.bindings?.[reading.id]?.policy.mode;
    })).toEqual(["sample", "off", "off"]);
    const binding = applied.runtime.bindings![stream.id]!;
    // How a reading is stored stays inside; the API names it by catalogue id.
    for (const field of ["entity_id", "telemetry_key", "accepted_topic"]) expect(binding).not.toHaveProperty(field);
    await expectNoHorizontalScroll(page);
    await expect(page.getByRole("button", { name: "View live", exact: true })).toHaveCount(0);
    await waitForCollectionReady(api, token!, applied, stream.broker_id);
    publisher = await connectAsync(process.env.MQTT_SOURCE_URL ?? "mqtt://127.0.0.1:1884", { clientId: `ui-${deviceId}` });
    for (const key of keys) await publisher.publishAsync(`tests/${localId}/${key}`, "25", { qos: 1 });
    const measured = async (readingId: string) => {
      const response = await api.get(`/api/v1/readings/${encodeURIComponent(readingId)}/measurements`, { headers });
      expect(response.ok(), await response.text()).toBe(true);
      return await response.json() as Array<{ value: number }>;
    };
    // Only the opted-in reading records; the others stay off.
    const unrecorded = keys.slice(1).map(key => applied.document.readings.find(item => item.topic === `tests/${localId}/${key}`)!.id);
    await expect.poll(async () => (await measured(stream.id)).length).toBeGreaterThan(0);
    for (const readingId of unrecorded) expect(await measured(readingId)).toEqual([]);
    for (const key of keys) await publisher.publishAsync(`tests/${localId}/${key}`, "26", { qos: 1 });
    await expect.poll(async () => {
      const response = await api.post("/api/v1/recording/status", { headers, data: { reading_ids: [stream.id] } });
      const status = await response.json();
      return status.runtime.latest_readings[stream.id]?.value;
    }).toEqual(26);
    await page.keyboard.press("ControlOrMeta+k");
    const receivingReading = page.getByRole("button", { name: "temperature, preview", exact: true });
    await expect(receivingReading.locator(".source-dot")).toHaveAttribute("data-filled", "true", { timeout: 15_000 });
    await expect(receivingReading).toHaveAccessibleDescription("Receiving data (last 2 minutes)");

    // Background collection continues after the page has been left.
    await page.goto("/anomalies");
    await publisher.publishAsync(`tests/${localId}/temperature`, "27", { qos: 1 });
    await expect.poll(async () => (await measured(stream.id)).some(point => point.value === 27)).toBe(true);
    await page.goto(`/?reading=${encodeURIComponent(stream.id)}`);
    await expect(preview.locator(".ex-history-latest strong")).toHaveText("27");
    await expect(preview.getByText("Reading preview", { exact: true })).toHaveCount(0);
    await expect(preview.getByRole("status").filter({ hasText: "Receiving" })).toHaveText("Receiving");
    await expect(preview.locator(".ex-history-latest time")).toHaveText(/^(just now|\d+ (seconds?|minutes?) ago)$/);
    await expect(preview.getByText("Value type", { exact: true })).toBeHidden();
    await preview.getByText("Source details", { exact: true }).click();
    await expect(preview.getByText("Value type", { exact: true })).toBeVisible();
    await preview.getByText("Source details", { exact: true }).click();
    await expect(preview.locator('.ex-preview-chart[role="img"]')).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.getByRole("button", { name: "Zoom in", exact: true }).click();
    await expect(page.getByRole("button", { name: "Reset zoom", exact: true })).toBeEnabled();
    await page.getByRole("button", { name: "Reset zoom", exact: true }).click();
    await expect(page.getByRole("button", { name: "Reset zoom", exact: true })).toBeDisabled();
    const allHistory = page.getByRole("group", { name: "Chart time range", exact: true }).getByRole("button", { name: "All", exact: true });
    await allHistory.click();
    await expect(allHistory).toHaveAttribute("aria-pressed", "true");
    await preview.getByRole("tab", { name: "Recording", exact: true }).click();
    await expect(collection.getByRole("radio", { name: /^At intervals/ })).toBeChecked();
    const stored = await api.get(`/api/v1/readings/${encodeURIComponent(stream.id)}/measurements/buckets`, { headers });
    expect(stored.ok(), await stored.text()).toBe(true);
    expect((await stored.json() as Array<{ value: number }>).some(point => point.value === 27)).toBe(true);
    for (const readingId of unrecorded) expect(await measured(readingId)).toEqual([]);

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/designs");
    await expect(page.getByRole("region", { name: "Graph composer" })).toBeVisible();
    await setAppearance(page, "Dark");
    await page.screenshot({ path: testInfo.outputPath("monitoring-shared-workspace.png") });
  } finally {
    await publisher?.endAsync();
    if (token) await removeTestCharger(api, token, deviceId);
    await api.dispose();
  }
});
