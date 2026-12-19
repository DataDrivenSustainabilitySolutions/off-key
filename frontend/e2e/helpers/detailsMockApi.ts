import type { Page, Route } from "@playwright/test";

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "authorization, content-type",
  "access-control-allow-methods": "GET, OPTIONS",
};
const CATEGORIES: Record<string, string> = { systemVoltage: "Voltage", systemCurrent: "Current" };

export const fulfillJson = (route: Route, json: unknown) => route.fulfill({ json, headers: CORS });

const E2E_TOKEN = `e2e.${Buffer.from(JSON.stringify({ sub: "1", user_id: 1, exp: 4_102_444_800 })).toString("base64")}.signature`;

/** What the session cookie renews into: a mocked sign-in that never expires. */
export const fulfillSessionRefresh = (route: Route) =>
  fulfillJson(route, { access_token: E2E_TOKEN, expires_in: 3600, session_expires_in: 12 * 3600 });

export type DetailsFeeds = {
  deviceId: string;
  sensors?: string[];
  /** First page of readings, then `laterTelemetry` once released. */
  telemetry: unknown[];
  laterTelemetry?: unknown[];
  /** First page of evidence, then `laterEvidence` once released. */
  evidence: unknown[];
  laterEvidence?: unknown[];
  anomalies?: unknown[];
  monitors?: unknown[];
  theme?: "light" | "dark";
};

/**
 * Serves the whole /details/:deviceId page from fixtures behind a signed-in session,
 * so the chart journeys need no running stack. Unknown API paths fail the test.
 */
export async function installDetailsMockApi(page: Page, {
  deviceId, sensors = ["systemVoltage"], telemetry, laterTelemetry = [], evidence, laterEvidence = [],
  anomalies = [], monitors = [], theme = "light",
}: DetailsFeeds) {
  const released = { telemetry: false, evidence: false };
  await page.addInitScript((preferredTheme) => {
    localStorage.setItem("token_storage_type", "remembered");
    localStorage.setItem("vite-ui-theme", preferredTheme);
  }, theme);

  await page.route("**/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const incremental = url.searchParams.has("after_created");
    const path = url.pathname.replace(/^\/api(?=\/v1\/)/u, "");
    // Every catalogue reading serves the same recorded values.
    const reading = /^\/v1\/readings\/([^/]+)\/measurements$/u.exec(path)?.[1];
    if (reading && sensors.includes(decodeURIComponent(reading))) {
      return fulfillJson(route, !incremental ? telemetry : released.telemetry ? laterTelemetry : []);
    }
    switch (path) {
      case "/v1/auth/refresh":
        return fulfillSessionRefresh(route);
      case "/v1/me":
        return fulfillJson(route, {
          id: 1, email: "charts@example.test", role: "admin",
          permissions: ["manage_sources", "manage_monitors", "manage_alarms", "manage_members"], is_active: true,
          is_verified: true, created_at: "2026-07-28T08:00:00.000Z",
        });
      case "/v1/favorites":
      case "/v1/conversations":
        return fulfillJson(route, []);
      case "/v1/catalogue":
        return fulfillJson(route, {
          document: {
            devices: [{ id: deviceId, label: deviceId }],
            readings: sensors.map(key => ({ id: key, device_id: deviceId, category: CATEGORIES[key] ?? key })),
          },
          runtime: { bindings: Object.fromEntries(sensors.map(key => [key, { device_id: deviceId }])) },
        });
      case "/v1/alarms":
        return fulfillJson(route, anomalies);
      case "/v1/monitors":
        return fulfillJson(route, monitors);
      case "/v1/monitors/overview":
        return fulfillJson(route, { monitors: [], authoring_enabled: true });
      case "/v1/evidence/chart":
        return fulfillJson(route, !incremental ? evidence : released.evidence ? laterEvidence : []);
      default:
        throw new Error(`Unexpected mocked API request: ${url.pathname}`);
    }
  });

  /** Releases the later pages and waits for the next incremental read of `path`. */
  const release = async (feeds: (keyof typeof released)[], path: string) => {
    for (const feed of feeds) released[feed] = true;
    const response = page.waitForResponse((candidate) =>
      candidate.url().includes(path) && candidate.url().includes("after_created"));
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await response;
  };
  return {
    publish: () => release(["telemetry", "evidence"], "/measurements"),
    publishTelemetry: () => release(["telemetry"], "/measurements"),
    releaseEvidence: () => release(["evidence"], "/v1/evidence/chart"),
  };
}
