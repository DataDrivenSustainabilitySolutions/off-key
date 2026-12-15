import type { LineSeriesOption, ScatterSeriesOption } from "echarts/charts";
import type {
  AriaComponentOption,
  AxisPointerComponentOption,
  BrushComponentOption,
  DataZoomComponentOption,
  GridComponentOption,
  LegendComponentOption,
  ToolboxComponentOption,
  TooltipComponentOption,
} from "echarts/components";
import type { ComposeOption } from "echarts/core";
import type { AnomalyMarker } from "@/lib/anomaly-utils";
import type { TelemetryHistory } from "@/types/telemetry-history";
import type { DetectorInputSeries } from "./detector-inputs";
import type { TimeValue } from "./telemetry-data";
import type { ValueCrosshair } from "./value-crosshair";
import {
  buildSelectedDetectorSeries,
  type SecondaryChartSeries,
  type SelectedDetectorIds,
  type TelemetryChartDetector,
} from "./telemetry-detectors";
import { groupTelemetryEvents, type TelemetryEventGroup } from "./telemetry-events";
import {
  alarmEpisodes,
  buildMonitoringChartOption,
  CHART_INSETS,
  READING_KEY,
  readingForecast,
  type MonitoringChartModel,
} from "./telemetry-chart-monitoring";
export {
  formatChartTime,
  formatNumber,
  formatTelemetryTooltip,
} from "./telemetry-chart-format";
export {
  buildMonitoringChartOption,
  CHART_INSETS,
  type MonitoringChartModel,
};

export type TelemetryChartOption = ComposeOption<
  | AriaComponentOption
  | AxisPointerComponentOption
  | BrushComponentOption
  | DataZoomComponentOption
  | GridComponentOption
  | LegendComponentOption
  | LineSeriesOption
  | ScatterSeriesOption
  | ToolboxComponentOption
  | TooltipComponentOption
> & {
  /** Reading panes that rule the hovered value across the pane; drawn by `EChart`, not by ECharts. */
  valueCrosshair?: ValueCrosshair;
};

type ChartViewport =
  | { mode: "live" }
  | { mode: "absolute"; startMs: number; endMs: number };

export interface ChartTimeRange {
  fromMs?: number;
  toMs?: number;
}

export interface ChartNavigationState {
  range: ChartTimeRange;
  viewport: ChartViewport;
  inspectionDataEndMs?: number;
}

export const DEFAULT_CHART_NAVIGATION: ChartNavigationState = {
  range: {},
  viewport: { mode: "live" },
};

export const areChartNavigationStatesEqual = (
  left: ChartNavigationState,
  right: ChartNavigationState,
): boolean =>
  left.range.fromMs === right.range.fromMs &&
  left.range.toMs === right.range.toMs &&
  left.inspectionDataEndMs === right.inspectionDataEndMs &&
  left.viewport.mode === right.viewport.mode &&
  (left.viewport.mode === "live" ||
    (right.viewport.mode === "absolute" &&
      left.viewport.startMs === right.viewport.startMs &&
      left.viewport.endMs === right.viewport.endMs));

export interface TelemetryChartModel {
  telemetry: import("./types").TelemetryChartSeries;
  pendingTelemetry: TimeValue[];
  anomalyMarkers: TelemetryEventGroup[];
  detectorInputs?: DetectorInputSeries[];
  secondarySeries: SecondaryChartSeries[];
  range: ChartTimeRange;
  extent?: [startMs: number, endMs: number];
}

export interface ChartThemeColors {
  foreground: string;
  mutedForeground: string;
  border: string;
  popover: string;
  popoverForeground: string;
  muted: string;
  primary: string;
  /** Categorical colours for detector inputs. */
  seriesPalette?: readonly string[];
  alarmBoundary?: string;
  alarmFill?: string;
  /** Observed values outside a forecast interval: a deviation, not an alarm. */
  outsideInterval?: string;
}

interface BuildTelemetryChartModelInput {
  telemetryName: string;
  telemetryUnit?: string;
  telemetryColor: string;
  telemetry: TimeValue[];
  presentation?: TelemetryHistory;
  /** Times that have a reading on the chart, when means stand for samples that are not loaded. */
  detectionTimes?: readonly number[];
  detectors: readonly TelemetryChartDetector[];
  pendingTelemetryTimestamps?: readonly number[];
  anomalyMarkers: AnomalyMarker[];
  detectorInputs?: DetectorInputSeries[];
  selectedDetectorIds?: SelectedDetectorIds;
  range?: ChartTimeRange;
}

export interface BuildTelemetryChartOptionInput {
  model: TelemetryChartModel;
  viewport: ChartViewport;
  timelineExtent?: readonly [startMs: number, endMs: number];
  timeZone: string;
  colors: ChartThemeColors;
  accessibleDescription: string;
  layout?: "standard" | "compact";
  valueType?: "number" | "boolean";
}

export const buildTelemetryChartModel = ({
  telemetryName,
  telemetryUnit,
  telemetryColor,
  telemetry,
  presentation,
  detectionTimes,
  detectors,
  pendingTelemetryTimestamps = [],
  anomalyMarkers,
  detectorInputs = [],
  selectedDetectorIds,
  range = {},
}: BuildTelemetryChartModelInput): TelemetryChartModel => {
  const telemetryTimes = telemetry.map(([time]) => time);
  const pendingTimes = new Set(pendingTelemetryTimestamps);
  const secondarySeries = buildSelectedDetectorSeries({ detectors, telemetryTimes: detectionTimes ?? telemetryTimes, selectedDetectorIds });
  const startMs = telemetryTimes[0];
  const endMs = telemetryTimes[telemetryTimes.length - 1];

  return {
    telemetry: {
      id: "telemetry",
      name: telemetryName,
      unit: telemetryUnit,
      color: telemetryColor,
      data: telemetry,
      presentation,
    },
    pendingTelemetry: telemetry.filter(([time]) => pendingTimes.has(time)),
    anomalyMarkers: groupTelemetryEvents(anomalyMarkers),
    detectorInputs,
    secondarySeries,
    range,
    extent: presentation?.extent ? [Date.parse(presentation.extent[0]), Date.parse(presentation.extent[1])]
      : startMs !== undefined && endMs !== undefined ? [startMs, endMs] : undefined,
  };
};

export const buildTelemetryChartOption = ({
  model, valueType = "number", ...options
}: BuildTelemetryChartOptionInput): TelemetryChartOption => buildMonitoringChartOption({
  ...options,
  model: { readings: [{ ...model.telemetry, valueType, pendingTelemetry: model.pendingTelemetry, inputKey: READING_KEY,
    anomalyMarkers: model.anomalyMarkers, alarmSpans: alarmEpisodes(model.secondarySeries) }],
    detectorInputs: model.detectorInputs?.filter(series => !series.reading),
    forecasts: model.detectorInputs?.filter(series => series.reading).map(series => readingForecast(series, alarmEpisodes(model.secondarySeries))), showResiduals: false,
    secondarySeries: model.secondarySeries, range: model.range, extent: model.extent },
});
