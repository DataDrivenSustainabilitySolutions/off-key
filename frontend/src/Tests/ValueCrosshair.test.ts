// @vitest-environment node
import { expect, it } from "vitest";
import { buildMonitoringChartOption, buildTelemetryChartModel, buildTelemetryChartOption } from "@/features/charts/telemetry-chart";
import { nearestValue } from "@/features/charts/value-crosshair";
import type { AnomalyMarker } from "@/lib/anomaly-utils";

const colors = { foreground: "#111", mutedForeground: "#666", border: "#ddd", popover: "#fff", popoverForeground: "#111", muted: "#eee", primary: "#0a7" };

it("takes the plotted value nearest the pointer's time, not the pointer's height", () => {
  const points = [[0, 1], [1_000, 2], [2_000, 3]] as const;
  expect(nearestValue(points, 400, 1_000)).toBe(1);
  expect(nearestValue(points, 600, 1_000)).toBe(2);
  expect(nearestValue(points, 5_000, 1_000)).toBeUndefined();
});

it("names no value across a pause in the line", () => {
  const points = [[0, 1], [1_000, null], [10_000, 4]] as const;
  expect(nearestValue(points, 1_000, 500)).toBeUndefined();
  expect(nearestValue(points, 1_000, 2_000)).toBe(1);
});

it("rules numeric readings on their own value axis and leaves booleans alone", () => {
  const option = (valueType: "number" | "boolean") => buildTelemetryChartOption({
    model: buildTelemetryChartModel({ telemetryName: "Voltage", telemetryColor: "#2563eb", anomalyMarkers: [], detectors: [],
      telemetry: [[0, 1], [1_000, 0]] }),
    valueType, viewport: { mode: "live" }, timeZone: "UTC", colors, accessibleDescription: "Voltage" });
  const numeric = option("number");
  const [pane] = numeric.valueCrosshair?.panes ?? [];
  const yAxes = numeric.yAxis as Array<{ id: string }>;
  expect(pane?.yAxisId).toBe(yAxes[0]?.id);
  expect(pane?.points).toEqual([[0, 1], [1_000, 0]]);
  expect(option("boolean").valueCrosshair?.panes).toEqual([]);
});

it("omits the floating axis tooltip when the crosshair already names every reading's time and value", () => {
  const build = (overrides: Partial<Parameters<typeof buildTelemetryChartModel>[0]> = {}, valueType: "number" | "boolean" = "number") =>
    buildTelemetryChartOption({
      model: buildTelemetryChartModel({
        telemetryName: "Voltage", telemetryColor: "#2563eb", anomalyMarkers: [], detectors: [],
        telemetry: [[0, 230], [1_000, 231]], ...overrides,
      }),
      valueType, viewport: { mode: "live" }, timeZone: "UTC", colors, accessibleDescription: "Voltage",
    });

  const plain = build();
  expect(plain.tooltip).toMatchObject({ trigger: "axis", showContent: false, axisPointer: { type: "line" } });

  // Anomaly event markers keep their item tooltip even when the plain axis tooltip is suppressed.
  const marker: AnomalyMarker = {
    timestamp: "1970-01-01T00:00:00.000Z", time: 0, value: 230,
    sample: { timestamp: "1970-01-01T00:00:00.000Z", time: 0, value: 230 },
    anomaly: {
      alarm_id: "alarm-1", timestamp: "1970-01-01T00:00:00.000Z", alarm_type: "spike",
      value: 0.01, value_type: "p_value", device_id: null, device_label: null,
      reading_ids: ["r1"], reading_labels: { r1: "Voltage" }, multivariate: false,
    },
    style: { color: "#ef4444", radius: 4, opacity: 0.9 },
  };
  const withEvent = build({ anomalyMarkers: [marker] });
  expect(withEvent.tooltip).toMatchObject({ showContent: false });
  const eventMark = (withEvent.series as Array<{ markPoint?: { data: Array<{ tooltip?: { trigger?: string; showContent?: boolean } }> } }>)[0]
    ?.markPoint?.data[0];
  expect(eventMark?.tooltip).toMatchObject({ trigger: "item", showContent: true });

  // Multi-reading numeric charts with no scores, forecasts or summaries also rely on their crosshairs.
  const multi = buildMonitoringChartOption({
    model: {
      readings: [
        { id: "r1", name: "Temp", color: "#2563eb", data: [[0, 20]], pendingTelemetry: [], anomalyMarkers: [] },
        { id: "r2", name: "Humidity", color: "#16a34a", data: [[0, 50]], pendingTelemetry: [], anomalyMarkers: [] },
      ],
      secondarySeries: [], range: {},
    },
    viewport: { mode: "live" }, timeZone: "UTC", colors, accessibleDescription: "Room",
  });
  expect(multi.tooltip).toMatchObject({ showContent: false });

  // Averaged plain numeric readings also rely on the crosshair axes and shaded min–max band.
  const averaged = build({
    presentation: {
      representation: "mean", interval_ms: 5_000, sample_count: 10, extent: ["1970-01-01T00:00:00.000Z", "1970-01-01T00:00:05.000Z"],
      points: [{ timestamp: "1970-01-01T00:00:02.500Z", value: 230.5, minimum: 229, maximum: 232, count: 10,
        start: "1970-01-01T00:00:00.000Z", end: "1970-01-01T00:00:05.000Z" }],
    },
  });
  expect(averaged.tooltip).toMatchObject({ showContent: false });
  // Charts with detail beyond plain numeric readings keep the floating tooltip.
  expect(build({}, "boolean").tooltip).toMatchObject({ showContent: true });
  expect(build({ pendingTelemetryTimestamps: [1_000] }).tooltip).toMatchObject({ showContent: true });
});
