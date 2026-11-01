import { expect, test, type Page } from "@playwright/test";

import { zoomChart } from "./helpers/chart";
import { setAppearance } from "./helpers/appearance";
import { installDetailsMockApi } from "./helpers/detailsMockApi";

const DEVICE_ID = "e2e-echarts";
const INITIAL_POINTS = [
  {
    timestamp: "2026-07-28T08:00:00.000Z",
    created: "2026-07-28T08:00:01.000Z",
    value: 229.8,
  },
  {
    timestamp: "2026-07-28T08:01:00.000Z",
    created: "2026-07-28T08:01:01.000Z",
    value: 230.4,
  },
  {
    timestamp: "2026-07-28T08:02:00.000Z",
    created: "2026-07-28T08:02:01.000Z",
    value: 231.1,
  },
  {
    timestamp: "2026-07-28T08:03:00.000Z",
    created: "2026-07-28T08:03:01.000Z",
    value: 230.7,
  },
];
const NEW_POINT = {
  timestamp: "2026-07-28T08:04:00.000Z",
  created: "2026-07-28T08:04:01.000Z",
  value: 232.2,
};
const ANOMALY = {
  alarm_id: "anomaly-e2e-1",
  timestamp: "2026-07-28T08:02:00.000Z",
  device_id: DEVICE_ID,
  device_label: DEVICE_ID,
  reading_ids: ["systemVoltage"],
  reading_labels: { systemVoltage: "systemVoltage" },
  multivariate: false,
  alarm_type: "spike",
  value: 0.01,
  value_type: "tail_pvalue",
  monitor_id: null,
};

/** Evidence for one voltage reading, scored half a minute after it arrived. */
const evidence = (
  timestamp: string,
  sequence: number,
  scores: Record<string, unknown>,
) => ({
  timestamp,
  created: new Date(Date.parse(timestamp) + 30_000).toISOString(),
  sequence_number: sequence,
  reading_ids: ["systemVoltage"],
  input_timestamps: { systemVoltage: timestamp },
  alarm: false,
  ...scores,
});
const STATIC_EVIDENCE = INITIAL_POINTS.slice(0, 3).map(({ timestamp }, index) =>
  evidence(timestamp, index + 1, {
    strategy: "static_baseline",
    monitor_id: "radar-service-e2e",
    restarted_martingale: 10 ** -index,
    threshold: 100,
    tracker_results: [
      {
        tracker_id: "primary",
        betting_function: "power",
        betting_parameters: { epsilon: 0.5 },
        alarm_statistic: "restarted_martingale",
        statistic_value: 10 ** -index,
        statistic_is_infinite: false,
        log_statistic_value: -index * Math.LN10,
        statistics: {},
        e_value: 1,
        e_value_is_infinite: false,
        log_e_value: 0,
        threshold: 100,
        alarm_fired: false,
        alarm_active: false,
        alarm_muted: false,
        alarm_count: 0,
        tested_count: 1,
      },
    ],
  }),
);
const adaptiveEvidence = (timestamp: string, sequence: number) =>
  evidence(timestamp, sequence, {
    strategy: "adaptive_stream",
    monitor_id: "adaptive-delayed",
    anomaly_score: sequence,
    restarted_martingale: null,
    threshold: 5,
  });
const STATIC_SERVICE = {
  id: "radar-service-e2e",
  display_name: "radar-static",
  reading_ids: ["systemVoltage"],
  active: true,
  monitoring_strategy: "static_baseline",
  operational_status: {
    stage: "operational",
    message_count: 3,
    processed_message_count: 3,
    is_stale: false,
  },
};

const ADAPTIVE_SERVICE = {
  id: "adaptive-delayed",
  display_name: "radar-delayed",
  reading_ids: ["systemVoltage"],
  active: true,
  monitoring_strategy: "adaptive_stream",
  operational_status: {
    stage: "operational",
    message_count: 2,
    processed_message_count: 2,
    is_stale: false,
  },
};

const installDetailsApi = async (
  page: Page,
  {
    telemetryTypes = ["systemVoltage"],
    telemetry = INITIAL_POINTS,
    anomalies = [ANOMALY],
    services = [STATIC_SERVICE] as unknown[],
    initialEvidence = STATIC_EVIDENCE,
    delayedEvidence = [] as unknown[],
  } = {},
) => {
  const api = await installDetailsMockApi(page, {
    deviceId: DEVICE_ID, sensors: telemetryTypes, telemetry, laterTelemetry: [NEW_POINT],
    evidence: initialEvidence, laterEvidence: delayedEvidence, anomalies, monitors: services,
  });
  return { publishNewTelemetry: api.publishTelemetry, releaseEvidence: api.releaseEvidence };
};

test.describe("Details telemetry ECharts", () => {
  test.use({
    timezoneId: "UTC",
    colorScheme: "light",
    contextOptions: { reducedMotion: "reduce" },
    viewport: { width: 1440, height: 1000 },
    storageState: { cookies: [], origins: [] },
  });

  test("anchors account controls in the sidebar footer beside the full-height chart workspace", async ({
    page,
  }) => {
    await installDetailsApi(page);
    await page.setViewportSize({ width: 1600, height: 900 });
    await page.goto(`/details/${DEVICE_ID}`);

    const sidebar = page.getByRole("complementary", { name: "Sidebar", exact: true });
    const workspaces = sidebar.getByRole("navigation", { name: "Workspace", exact: true });
    const account = sidebar.getByRole("button", { name: "Account menu", exact: true });
    const chart = page.getByTestId("telemetry-echart");
    await expect(account).toBeVisible();
    await expect(chart).toBeVisible();
    await expect(page.getByTestId("application-header")).toHaveCount(0);
    // Device details are opened from Reporting events.
    await expect(workspaces.getByRole("link", { name: "Reporting", exact: true })).toHaveAttribute("aria-current", "page");

    const [sidebarBox, accountBox, chartBox] = await Promise.all([
      sidebar.boundingBox(), account.boundingBox(), chart.boundingBox(),
    ]);
    expect(sidebarBox).not.toBeNull();
    expect(accountBox).not.toBeNull();
    expect(chartBox).not.toBeNull();
    // The account sits at the bottom of the sidebar, and the chart starts beside it.
    expect(900 - (accountBox!.y + accountBox!.height)).toBeLessThanOrEqual(24);
    expect(chartBox!.x).toBeGreaterThanOrEqual(sidebarBox!.x + sidebarBox!.width);
    expect(chartBox!.width).toBeGreaterThan(600);
  });

  test("renders linked panes, themes, accessibility, and responsive Canvas", async ({
    page,
  }) => {
    await installDetailsApi(page);
    await page.goto(`/details/${DEVICE_ID}`);

    const chart = page.getByTestId("telemetry-echart");
    const card = page
      .locator('[data-slot="card"]')
      .filter({ hasText: "System Voltage" })
      .first();
    await expect(chart).toBeVisible();
    await expect(page.getByRole("heading", { name: "Voltage" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Voltage (1)" })).toBeVisible();
    const desktopChartBox = await chart.boundingBox();
    expect(desktopChartBox).not.toBeNull();
    expect(desktopChartBox?.height).toBeGreaterThanOrEqual(520);
    expect(desktopChartBox?.height).toBeLessThanOrEqual(522);
    await expect(chart.locator("canvas")).toHaveCount(1);
    await expect(chart).toHaveAttribute(
      "aria-label",
      /logarithmic static-evidence series.*UTC/u,
    );
    await expect(card.getByText(/Current System Voltage:/u)).toBeVisible();
    await expect(card.getByText(/Restarted e-process/u)).toBeVisible();
    await setAppearance(page, "Dark");
    await expect(page.locator("html")).toHaveClass(/dark/u);

    await page.setViewportSize({ width: 390, height: 844 });
    await card.scrollIntoViewIfNeeded();
    const chartBox = await chart.boundingBox();
    expect(chartBox?.width).toBeLessThanOrEqual(358);
    expect(chartBox?.height).toBeGreaterThanOrEqual(516);
    expect(chartBox?.height).toBeLessThanOrEqual(524);
    await expect(chart.locator("canvas")).toBeVisible();
  });

  test("zooms, preserves inspection during polling, and returns to live", async ({
    page,
  }) => {
    const api = await installDetailsApi(page);
    await page.goto(`/details/${DEVICE_ID}`);

    const chart = page.getByTestId("telemetry-echart");
    const card = page.locator('[data-slot="card"]').filter({ has: chart });
    await expect(chart).toBeVisible();
    await zoomChart(page, card);

    await expect(page.getByRole("button", { name: "Return to live" })).toBeVisible();
    await api.publishNewTelemetry();
    await expect(page.getByText("New data available")).toBeVisible();

    await page.getByRole("button", { name: "Return to live" }).click();
    await expect(page.getByRole("button", { name: "Return to live" })).toBeHidden();

    await zoomChart(page, card);
    await expect(page.getByRole("button", { name: "Return to live" })).toBeVisible();
    await page.getByRole("button", { name: "Past hour" }).click();
    await expect(page.getByRole("button", { name: "Return to live" })).toBeHidden();
  });

  test("fills delayed evidence retroactively without moving the viewport", async ({
    page,
  }) => {
    const api = await installDetailsApi(page, {
      telemetry: INITIAL_POINTS.slice(0, 2),
      anomalies: [],
      services: [ADAPTIVE_SERVICE],
      initialEvidence: [adaptiveEvidence("2026-07-28T08:00:00.000Z", 1)],
      delayedEvidence: [adaptiveEvidence("2026-07-28T08:01:00.000Z", 2)],
    });
    await page.goto(`/details/${DEVICE_ID}`);

    const card = page
      .locator('[data-slot="card"]')
      .filter({ hasText: "System Voltage" })
      .first();
    await expect(card.getByText("1 awaiting score")).toBeVisible();
    await zoomChart(page, card);
    await expect(
      card.getByRole("button", { name: "Return to live" }),
    ).toBeVisible();

    await api.releaseEvidence();

    await expect(card.getByText("1 awaiting score")).toBeHidden();
    await expect(card.getByText(/Anomaly score: now .*score 2, threshold/u)).toBeVisible();
    await expect(
      card.getByRole("button", { name: "Return to live" }),
    ).toBeVisible();
  });

  test("optionally mirrors horizontal navigation across chart views", async ({
    page,
  }) => {
    await installDetailsApi(page, {
      telemetryTypes: ["systemVoltage", "systemCurrent"],
    });
    await page.goto(`/details/${DEVICE_ID}`);

    const voltageCard = page
      .locator('[data-slot="card"]')
      .filter({ hasText: "System Voltage" })
      .first();
    const currentCard = page
      .locator('[data-slot="card"]')
      .filter({ hasText: "System Current" })
      .first();
    await expect(voltageCard.getByTestId("telemetry-echart")).toBeVisible();
    await currentCard.scrollIntoViewIfNeeded();
    await expect(currentCard.getByTestId("telemetry-echart")).toBeVisible();

    await zoomChart(page, voltageCard);
    await page.getByRole("button", { name: "Current (1)" }).click();
    await expect(voltageCard).toHaveCount(0);
    await expect(page).toHaveURL(/category=Current/u);
    await page.getByRole("button", { name: "All categories (2)" }).click();
    await expect(voltageCard.getByRole("button", { name: "Return to live" })).toBeVisible();
    await voltageCard.getByRole("button", { name: "Return to live" }).click();

    const linkButton = page.getByRole("button", {
      name: "Link chart navigation",
    });
    await expect(linkButton).toHaveAttribute("aria-pressed", "false");

    await zoomChart(page, voltageCard);
    await expect(
      voltageCard.getByRole("button", { name: "Return to live" }),
    ).toBeVisible();
    await currentCard.scrollIntoViewIfNeeded();
    await expect(
      currentCard.getByRole("button", { name: "Return to live" }),
    ).toBeHidden();

    await linkButton.click();
    await expect(
      page.getByRole("button", { name: "Unlink chart navigation" }),
    ).toHaveAttribute("aria-pressed", "true");
    await currentCard.scrollIntoViewIfNeeded();
    await expect(
      currentCard.getByRole("button", { name: "Return to live" }),
    ).toBeVisible();

    await currentCard.getByRole("button", { name: "Return to live" }).click();
    await expect(
      page.getByRole("button", { name: "Return to live" }),
    ).toHaveCount(0);

    await page.getByRole("button", { name: "Unlink chart navigation" }).click();
    await zoomChart(page, voltageCard);
    await expect(
      voltageCard.getByRole("button", { name: "Return to live" }),
    ).toBeVisible();
    await currentCard.scrollIntoViewIfNeeded();
    await expect(
      currentCard.getByRole("button", { name: "Return to live" }),
    ).toBeHidden();
  });
});
