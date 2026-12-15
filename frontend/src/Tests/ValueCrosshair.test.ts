// @vitest-environment node
import { expect, it } from "vitest";
import { buildTelemetryChartModel, buildTelemetryChartOption } from "@/features/charts/telemetry-chart";
import { nearestValue } from "@/features/charts/value-crosshair";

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
