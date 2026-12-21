import { expect, test, type Page } from "@playwright/test";
import { installSidebarMockApi } from "./helpers/sidebarMockApi";
import { fulfillJson } from "./helpers/detailsMockApi";

const START = Date.parse("2026-11-11T12:00:00Z");
const at = (index: number) => new Date(START + index * 1000).toISOString();
const tempSeries = Array.from({ length: 120 }, (_, i) => ({
  timestamp: at(i),
  value: 180 + Math.sin(i / 10) * 1.2 + (i >= 95 ? 0.6 : 0),
}));
const pressureSeries = Array.from({ length: 120 }, (_, i) => ({
  timestamp: at(i),
  value: 2.4 + Math.cos(i / 12) * 0.05 + (i >= 95 ? 0.9 : 0),
}));

const evidence = tempSeries.slice(16).map((point, offset) => {
  const idx = offset + 16;
  const spiking = idx >= 95;
  const score = spiking ? 11.4 : 0.7;
  return {
    monitor_id: "mv-monitor",
    timestamp: point.timestamp,
    created: point.timestamp,
    sequence_number: offset + 1,
    reading_ids: ["oven-temp", "oven-pressure"],
    input_timestamps: { "oven-temp": point.timestamp, "oven-pressure": point.timestamp },
    strategy: "component_graph",
    model_type: "window_scorer",
    anomaly_score: score,
    threshold: 4.0,
    alarm: spiking,
    muted: false,
    restarted_martingale: null,
    detector_inputs: [{
      detector_id: "scorer",
      inputs: { "oven-temp": point.value, "oven-pressure": pressureSeries[idx]!.value },
    }],
    detector_results: [{
      detector_id: "scorer",
      score,
      surprise: null,
      attributions: spiking
        ? [
          { target: "oven-temp", score: 2.51, share: 0.22 },
          { target: "oven-pressure", score: 8.89, share: 0.78 },
        ]
        : [
          { target: "oven-temp", score: 0.35, share: 0.5 },
          { target: "oven-pressure", score: 0.35, share: 0.5 },
        ],
    }],
    forecasts: [],
  };
});

async function installMultivariateMockApi(page: Page, theme: "light" | "dark") {
  await installSidebarMockApi(page, { theme, favourites: [] });
  const peak = evidence[evidence.length - 1]!;
  await page.route("**/v1/**", async route => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^\/api(?=\/v1\/)/u, "");
    if (path === "/v1/catalogue") {
      return fulfillJson(route, {
        revision: 1,
        can_edit: true,
        storage_origin: "saved",
        document: {
          format: "aberration-system",
          schema_version: 1,
          label: "Multivariate fixture",
          default_policy: { mode: "off" },
          brokers: [{ id: "plant", label: "Plant broker", host: "plant.example.invalid", protocol: "mqtt", port: 1883, transport: "tcp", tls: false }],
          devices: [{ id: "oven-1", label: "Curing oven 1", broker_id: "plant", kind: "oven" }],
          groups: [],
          readings: [
            { id: "oven-temp", label: "Zone 1 temperature", broker_id: "plant", device_id: "oven-1", topic: "oven/temp", category: "Temperature", value_type: "number", unit: "°C" },
            { id: "oven-pressure", label: "Chamber pressure", broker_id: "plant", device_id: "oven-1", topic: "oven/pressure", category: "Pressure", value_type: "number", unit: "bar" },
          ],
        },
        runtime: {
          mode: "collection",
          message: "",
          bindings: {
            "oven-temp": { policy: { mode: "original", interval_seconds: 1 } },
            "oven-pressure": { policy: { mode: "original", interval_seconds: 1 } },
          },
        },
      });
    }
    if (path === "/v1/monitors/overview") {
      return fulfillJson(route, {
        monitors: [{
          id: "mv-monitor",
          display_name: "Oven correlation",
          reading_ids: ["oven-temp", "oven-pressure"],
          model_type: "window_scorer",
          monitoring_strategy: "component_graph",
          active: true,
          operational_status: { stage: "operational", is_stale: false, message_count: 120, processed_message_count: 104, updated_at: at(119) },
        }],
      });
    }
    if (path === "/v1/monitors/mv-monitor") {
      return fulfillJson(route, {
        id: "mv-monitor",
        display_name: "Oven correlation",
        reading_ids: ["oven-temp", "oven-pressure"],
        active: true,
        configuration: { monitoring: {}, performance_config: {} },
        operational_status: { stage: "operational", is_stale: false },
      });
    }
    if (path === "/v1/evidence/chart") {
      return fulfillJson(route, url.searchParams.has("after_created") ? [] : evidence);
    }
    if (path === "/v1/readings/oven-temp/measurements") {
      return fulfillJson(route, url.searchParams.has("after_created") ? [] : tempSeries);
    }
    if (path === "/v1/readings/oven-pressure/measurements") {
      return fulfillJson(route, url.searchParams.has("after_created") ? [] : pressureSeries);
    }
    if (path === "/v1/alarms/mv-alarm-1") {
      return fulfillJson(route, {
        alarm: {
          alarm_id: "mv-alarm-1",
          timestamp: peak.timestamp,
          device_id: "oven-1",
          device_label: "Curing oven 1",
          reading_ids: ["oven-temp", "oven-pressure"],
          reading_labels: { "oven-temp": "Zone 1 temperature", "oven-pressure": "Chamber pressure" },
          multivariate: true,
          alarm_type: "component_graph",
          value: 11.4,
          value_type: "anomaly_score",
          monitor_id: "mv-monitor",
        },
        evidence: peak,
      });
    }
    return route.fallback();
  });
}

async function expectVisibleAttributionBars(region: ReturnType<Page["getByRole"]>) {
  const box = region;
  const borderColor = await box.evaluate(el => getComputedStyle(el).borderTopColor);
  expect(borderColor).not.toBe("rgba(0, 0, 0, 0)");
  const fillBg = await box.locator(".sa-bar-fill").first().evaluate(el => getComputedStyle(el).backgroundColor);
  expect(fillBg).not.toBe("rgba(0, 0, 0, 0)");
  const fillWidth = await box.locator(".sa-bar-fill").first().evaluate(el => el.getBoundingClientRect().width);
  expect(fillWidth).toBeGreaterThan(20);
}

for (const theme of ["light", "dark"] as const) {
  test(`multivariate sensor attributions render cleanly in monitor and anomaly views (${theme})`, async ({ page }, testInfo) => {
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    await installMultivariateMockApi(page, theme);

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/?service=mv-monitor&tab=evidence");
    const history = page.getByRole("region", { name: "Monitoring history", exact: true });
    const latestAttrs = history.getByRole("region", { name: "Latest sensor contributions" });
    await expect(latestAttrs).toBeVisible();
    await expect(latestAttrs.locator(".sa-label")).toHaveText(["Chamber pressure", "Zone 1 temperature"]);
    await expect(latestAttrs).toContainText("78%");
    await expect(latestAttrs).toContainText("22%");
    await expectVisibleAttributionBars(latestAttrs);
    await latestAttrs.scrollIntoViewIfNeeded();
    await history.screenshot({ path: testInfo.outputPath(`mv-monitor-${theme}-desktop.png`) });

    await page.setViewportSize({ width: 390, height: 844 });
    await latestAttrs.scrollIntoViewIfNeeded();
    await latestAttrs.screenshot({ path: testInfo.outputPath(`mv-monitor-attrs-${theme}-phone.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/anomalies/mv-alarm-1");
    const anomalyAttrs = page.getByRole("region", { name: "Estimated sensor contributions" });
    await expect(anomalyAttrs).toBeVisible();
    await expect(anomalyAttrs.locator(".sa-label")).toHaveText(["Chamber pressure", "Zone 1 temperature"]);
    await expect(anomalyAttrs).toContainText("78%");
    await expect(anomalyAttrs).toContainText("22%");
    await expectVisibleAttributionBars(anomalyAttrs);
    await page.screenshot({ path: testInfo.outputPath(`mv-anomaly-${theme}-desktop.png`) });

    await page.setViewportSize({ width: 390, height: 844 });
    await anomalyAttrs.scrollIntoViewIfNeeded();
    await page.screenshot({ path: testInfo.outputPath(`mv-anomaly-${theme}-phone.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    expect(errors).toEqual([]);
  });
}
