// @vitest-environment node
import { expect, it } from "vitest";
import { buildTelemetryChartModel, buildTelemetryChartOption } from "@/features/charts/telemetry-chart";

const colors = { foreground: "#111", mutedForeground: "#666", border: "#ddd", popover: "#fff", popoverForeground: "#111", muted: "#eee", primary: "#0a7" };
const model = buildTelemetryChartModel({ telemetryName: "Voltage AC1", telemetryUnit: "V", telemetryColor: "#2563eb",
  anomalyMarkers: [], detectors: [], telemetry: [[0, 233.4], [1000, 234.1]] });
const valueAxis = (layout: "compact" | "standard") => (buildTelemetryChartOption({ model, viewport: { mode: "live" },
  timeZone: "UTC", colors, accessibleDescription: "Voltage AC1", layout }) as unknown as { yAxis: Array<{ name?: string }> }).yAxis[0];

it("leaves the unit to the latest value on a reading's own chart and names it on the full chart", () => {
  expect(valueAxis("compact")).not.toHaveProperty("name");
  expect(valueAxis("standard")?.name).toBe("Voltage AC1 (V)");
});
