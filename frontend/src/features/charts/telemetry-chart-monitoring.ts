import type { LineSeriesOption, ScatterSeriesOption } from "echarts/charts";
import type { GridComponentOption, LegendComponentOption } from "echarts/components";
import { color as chartColor } from "echarts/core";
import { compactAxis, formatAxisValue } from "./axis-labels";
import type { DetectorInputSeries } from "./detector-inputs";
import { buildForecastChartSeries, formatForecastTooltip } from "./forecast-chart";
import { formatForecastValue, type ForecastEvidenceSeries } from "./forecast-evidence";
import { bandSeries, historyBandSeries, historyChartData } from "./history-presentation";
import { formatMonitoringObservationTooltip } from "./monitoring-tooltip";
import {
  DEFAULT_SERIES_PALETTE,
  formatChartTime,
  formatNumber,
  formatTelemetryTooltip,
  withRationale,
} from "./telemetry-chart-format";
import type {
  BuildTelemetryChartOptionInput,
  ChartTimeRange,
  TelemetryChartOption,
} from "./telemetry-chart";
import { getPauseLimit } from "./telemetry-data";
import { buildDetectionSeriesOption, buildExcursionSeries, buildThresholdSeriesOption } from "./telemetry-detection-series";
import type { SecondaryChartSeries } from "./telemetry-detectors";
import { buildTelemetryEventMarkPoints } from "./telemetry-events";
import { getChartDomain, type DetectionValueBounds } from "./telemetry-thresholds";
import { localMidnights, timeAxisLabelFormatter } from "./time-axis";
import type { MonitoringChartReading } from "./types";

interface ChartMarker { timeMs: number; label: string }

export interface MonitoringChartModel {
  readings: MonitoringChartReading[];
  forecasts?: ForecastEvidenceSeries[];
  intervalLabel?: string;
  showResiduals?: boolean;
  /** The features the detectors scored, in their own pane under the readings. */
  detectorInputs?: DetectorInputSeries[];
  secondarySeries: SecondaryChartSeries[];
  range: ChartTimeRange;
  extent?: [startMs: number, endMs: number];
  /** What the monitor watches and its limits, said beside an alarm. */
  rationale?: { watches: string; limits: string };
  /** Where the monitor started, was retuned, taken live or stopped: a labelled rule across the readings. */
  markers?: ChartMarker[];
}

export const READING_KEY = "reading";

/** Where the shown detector held an alarm, so the reading carries the same red as the monitor's own page. */
export const alarmEpisodes = (series: readonly SecondaryChartSeries[]): Array<[number, number]> => {
  const spans: Array<[number, number]> = [];
  let open: [number, number] | undefined;
  for (const point of series[0]?.data ?? []) {
    // A point without a result is a pause the score line breaks at: an alarm does not run across it.
    if (!point.observation) { open = undefined; continue; }
    if (point.observation.alarmActive) {
      if (open) open[1] = point.value[0];
      else spans.push(open = [point.value[0], point.value[0]]);
    } else open = undefined;
  }
  return spans;
};

/** A forecast of the reading itself, as the monitor's own chart draws it: over the reading. */
export const readingForecast = (series: DetectorInputSeries, alarms: ReadonlyArray<readonly [number, number]>): ForecastEvidenceSeries => {
  const observed = new Map(series.data.map(([time, value]) => [time, value]));
  const alarmed = (time: number) => alarms.some(([start, end]) => time >= start && time <= end);
  return { id: series.id, detectorId: series.id, inputId: series.id, name: series.name, lead: null, readingId: READING_KEY, slot: null,
    data: (series.forecast ?? []).map(([time, expected, lower, upper]) => ({ value: [time, expected, lower, upper],
      ...(expected === null ? {} : { forecastObservation: { time, evaluationTime: time, observed: observed.get(time) ?? null,
        expected, lower, upper, alarm: alarmed(time) } }) })) };
};

/** The padded ends of a detection pane are room around its values, not values to read. */
const labelWithin = (bounds: DetectionValueBounds | undefined, format: (value: number) => string) =>
  (value: number): string => bounds && (value <= bounds.minimum || value >= bounds.maximum) ? "" : format(Number(value));

type Plotted = readonly [time: number, value: number | null, ...rest: unknown[]];
/**
 * Values with no line to either side, such as one sample between two pauses. A line
 * draws nothing for one, so it gets a dot. A reading or input line shows a single value
 * itself; a score line never draws a symbol, so `single` gives its only result a dot too.
 */
const loneDots = (id: string, name: string, points: readonly Plotted[], color: string, axis: number, size: number,
  single = false): ScatterSeriesOption[] => {
  const data = points.length < 2 && !single ? [] : points.flatMap(([time, value], index) =>
    value !== null && (points[index - 1]?.[1] ?? null) === null && (points[index + 1]?.[1] ?? null) === null ? [[time, value]] : []);
  return data.length ? [{ id: `history-dot:${id}`, name, type: "scatter", xAxisIndex: axis, yAxisIndex: axis, data,
    symbolSize: size, itemStyle: { color }, silent: true, emphasis: { disabled: true }, tooltip: { show: false },
    animation: false, z: 3 }] : [];
};

/** Zero when the values are non-negative and the padded scale would dip below it; otherwise the automatic minimum. */
const nonNegativeFloor = ({ min, max }: { min: number; max: number }): number =>
  (min >= 0 && min - (max - min) * 0.1 < 0 ? 0 : null) as number;

/** The newest value, lifted off the line so the eye lands on where the reading is now. */
function latestValueMark(points: ReadonlyArray<readonly [number, number | null, ...unknown[]]>, color: string, rim: string) {
  for (let index = points.length - 1; index >= 0; index -= 1) {
    const [time, value] = points[index]!;
    if (value === null) continue;
    return [{ name: "Latest value", coord: [time, value], symbol: "circle", symbolSize: 9, silent: true,
      itemStyle: { color, borderColor: rim, borderWidth: 2, shadowBlur: 10, shadowColor: chartColor.modifyAlpha(color, 0.55) ?? color } }];
  }
  return [];
}

type BuildMonitoringChartOptionInput = Omit<BuildTelemetryChartOptionInput, "model" | "valueType" | "layout"> & {
  model: MonitoringChartModel;
  layout?: "standard" | "compact" | "monitoring";
};

/** Where the plot begins and ends inside the chart, so what is drawn beside a chart lines up with its time axis. */
export const CHART_INSETS = { monitoring: { left: 52, right: 18 }, compact: { left: 44, right: 16 } } as const;

export const buildMonitoringChartOption = ({
  model,
  viewport,
  timelineExtent,
  timeZone,
  colors,
  accessibleDescription,
  layout = "standard",
}: BuildMonitoringChartOptionInput): TelemetryChartOption => {
  const monitoring = layout === "monitoring";
  const compact = layout !== "standard";
  const hasStaticPane = model.secondarySeries.some((series) => series.pane === "static");
  const hasAdaptivePane = model.secondarySeries.some((series) => series.pane === "adaptive");
  const relativeScore = model.secondarySeries.some((series) => series.pane === "adaptive" && series.relative);
  const detectorInputs = model.detectorInputs ?? [];
  const forecasts = model.forecasts ?? [];
  const residualForecasts = model.showResiduals === false ? [] : forecasts;
  const hasInputsPane = detectorInputs.length > 0 || forecasts.some(forecast => !forecast.readingId);
  const panes = [
    ...model.readings.map(reading => reading.id),
    ...(hasInputsPane ? ["inputs"] : []),
    ...residualForecasts.map(forecast => `residual:${forecast.id}`),
    ...(hasStaticPane ? ["static"] : []),
    ...(hasAdaptivePane ? ["adaptive"] : []),
  ] as const;
  const xAxisIndices = panes.map((_, index) => index);
  const domain = getChartDomain(timelineExtent ?? model.extent, model.range);
  const boundsByPane = new Map(model.secondarySeries.map((series) => [series.pane, series.bounds]));
  const units = new Map<string, string>();
  for (const reading of model.readings) if (reading.unit) units.set(reading.name, reading.unit);

  const formatTick = (compact = true) => (value: number) => formatAxisValue(Number(value), compact);
  const grid: GridComponentOption[] = monitoring
    ? panes.map((_, index) => ({ ...CHART_INSETS.monitoring,
        top: 28 + index * 148 + (forecasts.length ? 60 * Math.min(index, model.readings.length) : 0),
        height: forecasts.length && index < model.readings.length ? 160 : 100 }))
    : compact
    ? panes.map((_, index) => ({
        ...CHART_INSETS.compact,
        top: index === 0 ? 12 : 242 + (index - 1) * 164,
        ...(panes.length === 1 ? { bottom: 76 } : { height: index === 0 ? 178 : 112 }),
      }))
    : panes.length === 1
    ? [{ left: 68, right: 40, top: 58, bottom: 84 }]
    : panes.length === 2
      ? [
          { left: 68, right: 40, top: 58, height: 185 },
          { left: 68, right: 40, top: 290, height: 135 },
        ]
    : panes.map((_, index) => index === 0
        ? { left: 68, right: 40, top: 58, height: 180 }
        : { left: 68, right: 40, top: 288 + (index - 1) * 162, height: 120 });
  const visibleSpan = viewport.mode === "absolute" ? viewport.endMs - viewport.startMs
    : domain ? domain[1] - domain[0] : Infinity;
  const axisLabel = {
    color: colors.mutedForeground,
    fontSize: 12,
    formatter: timeAxisLabelFormatter(timeZone, visibleSpan, !compact),
    rich: { day: { color: colors.foreground, fontSize: 12, fontWeight: 600 } },
    hideOverlap: true,
    alignMinLabel: "left" as const,
    alignMaxLabel: "right" as const,
  };
  const xAxis = xAxisIndices.map((_, index) => ({
    id: `${panes[index]}-time`,
    type: "time" as const,
    gridIndex: index,
    ...(compact ? { splitNumber: 4 } : {}),
    min: domain?.[0],
    max: domain?.[1],
    axisLabel: index < panes.length - 1 ? { show: false } : axisLabel,
    axisLine: { lineStyle: { color: colors.border } },
    axisTick: { show: false },
    splitLine: { show: false },
    // One hairline crosses every pane; only the time axis under the last one names its time.
    axisPointer: { show: true, snap: false, label: { show: index === panes.length - 1,
      formatter: (params: { value: number | string | Date }) => formatChartTime(Number(params.value), timeZone, "axis") } },
    name:
      !compact && index === panes.length - 1 ? `Local time (${timeZone})` : undefined,
    nameLocation: "middle" as const,
    nameGap: 35,
    nameTextStyle: { color: colors.mutedForeground, fontSize: 12 },
  }));
  const dataZoomRange =
    viewport.mode === "absolute"
      ? { startValue: viewport.startMs, endValue: viewport.endMs }
      : domain
        ? { startValue: domain[0], endValue: domain[1] }
        : { start: 0, end: 100 };

  // Faint dashed rules at each local midnight, beside the dated tick labels.
  const dayBreaks = (domain ? localMidnights(domain[0], domain[1], timeZone) : []).map(time => ({ xAxis: time,
    lineStyle: { color: colors.mutedForeground, type: "dashed" as const, width: 1, opacity: 0.35 } }));
  const dayBreakLine = { silent: true, animation: false, symbol: ["none", "none"], label: { show: false }, z: 1,
    data: dayBreaks };
  // Each start, retune, take-live and stop of the monitor, named at the top of the first pane.
  const markerLines = (model.markers ?? []).map(marker => ({ xAxis: marker.timeMs,
    lineStyle: { color: colors.primary, type: "dotted" as const, width: 1, opacity: 0.7 },
    label: { show: true, formatter: marker.label, position: "insideEndTop" as const, color: colors.mutedForeground, fontSize: 12 } }));

  const alarmColor = colors.alarmBoundary ?? "#dc2626";
  // Value rules stay behind the data: a solid hairline, lighter than the border it borrows from.
  const quietRule = { lineStyle: { color: colors.border, type: "solid" as const, width: 1, opacity: 0.6 } };
  // How far from the pointer each series still speaks: see `formatTelemetryTooltip`.
  const reach = new Map<string, number>();
  const means = new Set<string>();
  const valueTimes = (points: readonly Plotted[]) => points.flatMap(([time, value]) => value === null ? [] : [time]);
  const historyBands: LineSeriesOption[] = [];
  const dots: ScatterSeriesOption[] = [];
  // Alarm episodes the width cannot separate, such as an alarm flapping around its threshold, read as one.
  const joinWithin = Number.isFinite(visibleSpan) ? visibleSpan / 150 : 0;
  const displays = model.readings.map(reading => reading.presentation && historyChartData(reading.presentation));
  const telemetrySeries: LineSeriesOption[] = model.readings.map((reading, index) => {
    const valueType = reading.valueType ?? "number";
    const telemetryValueExtent = reading.data.reduce<[number, number] | undefined>((extent, [, value]) =>
      extent ? [Math.min(extent[0], value), Math.max(extent[1], value)] : [value, value], undefined);
    const display = displays[index];
    if (display) historyBands.push(...historyBandSeries(reading.id, display, reading.color, index));
    dots.push(...loneDots(reading.id, reading.name, display?.map(point => point.value) ?? reading.data, reading.color, index, 5));
    // A mean speaks for its own interval; a recorded sample as far as its line would bridge.
    // A thinned raw view keeps a few readings per column; each still speaks across its column.
    reach.set(reading.id, reading.presentation?.representation === "mean" ? reading.presentation.interval_ms
      : Math.max(reading.presentation?.column_ms ?? 0, getPauseLimit(valueTimes(display?.map(point => point.value) ?? reading.data))));
    // Consecutive alarm results are one episode: a soft band from its first to its last
    // result, and a line where it began. A single result is that line alone.
    const alarmSpans = (reading.alarmSpans ?? []).reduce<Array<[number, number]>>((joined, [start, end]) => {
      const last = joined[joined.length - 1];
      if (last && start - last[1] <= joinWithin) last[1] = Math.max(last[1], end);
      else joined.push([start, end]);
      return joined;
    }, []);
    const episodes = alarmSpans.filter(([start, end]) => end > start);
    return {
      id: reading.id,
      name: reading.name,
      type: "line",
      xAxisIndex: index,
      yAxisIndex: index,
      data: display?.map(point => point.summary ? point : point.value) ?? reading.data,
      smooth: false,
      step: valueType === "boolean" ? "end" : false,
      showSymbol: (display?.length ?? reading.data.length) === 1,
      symbolSize: 5,
      sampling: valueType === "number" && !display ? "lttb" : "none",
      connectNulls: false,
      lineStyle: { color: reading.color, width: 2, join: "round", cap: "round" },
      itemStyle: { color: reading.color },
      // A reading alone in its pane rests on a fade of its own colour; a forecast band needs the pane clear.
      // Options merge into the live chart, so the fade is switched off by opacity, not by leaving it out.
      areaStyle: { origin: "start" as const,
        opacity: 0,
        color: { type: "linear" as const, x: 0, y: 0, x2: 0, y2: 1, colorStops: [
          { offset: 0, color: chartColor.modifyAlpha(reading.color, 0.16) ?? reading.color },
          { offset: 1, color: chartColor.modifyAlpha(reading.color, 0) ?? "transparent" }] } },
      emphasis: { disabled: true },
      animation: false,
      z: 3,
      markPoint: {
        symbol: "circle",
        label: { show: false },
        data: [...buildTelemetryEventMarkPoints(reading.anomalyMarkers, {
          timeZone, colors,
          extent: viewport.mode === "absolute" ? [viewport.startMs, viewport.endMs] : domain,
          unit: reading.unit, telemetryValueExtent,
        }), ...(valueType === "number" ? latestValueMark(display?.map(point => point.value) ?? reading.data, reading.color, colors.popover) : [])],
      },
      ...(episodes.length ? { markArea: { silent: true, animation: false, label: { show: false },
        itemStyle: { color: colors.alarmFill ?? "rgba(220, 38, 38, 0.12)" },
        data: episodes.map(([start, end]) => [{ xAxis: start }, { xAxis: end }]) } } : {}),
      ...(alarmSpans.length || dayBreaks.length || (index === 0 && markerLines.length) ? { markLine: { ...dayBreakLine,
        data: [...alarmSpans.map(([start]) => ({ xAxis: start,
          lineStyle: { color: alarmColor, width: 1, opacity: 0.55, type: "solid" as const } })), ...dayBreaks, ...(index === 0 ? markerLines : [])],
      } } : {}),
    };
  });

  const pendingTelemetrySeries: ScatterSeriesOption[] = model.readings.flatMap((reading, index) =>
    reading.pendingTelemetry.length > 0
      ? [{
          id: `pending-${reading.id}`,
          name: "Awaiting anomaly score",
          type: "scatter",
          xAxisIndex: index,
          yAxisIndex: index,
          data: reading.pendingTelemetry,
          symbol: "emptyCircle",
          symbolSize: 8,
          itemStyle: {
            color: colors.popover,
            borderColor: colors.mutedForeground,
            borderWidth: 1.5,
          },
          emphasis: { disabled: true },
          animation: false,
          z: 5,
        }]
      : []);

  const inputsPane = panes.indexOf("inputs");
  const palette = colors.seriesPalette?.length ? colors.seriesPalette : DEFAULT_SERIES_PALETTE;
  detectorInputs.forEach((series, index) => {
    const forecastId = `forecast:${series.id.slice("input:".length)}`;
    reach.set(series.id, getPauseLimit(valueTimes(series.data)));
    if (series.forecast) reach.set(forecastId, getPauseLimit(valueTimes(series.forecast)));
    if (series.range) means.add(series.id).add(forecastId);
    dots.push(...loneDots(series.id, series.name, series.data, palette[index % palette.length]!, inputsPane, 4));
  });
  // The range a feature covered within each interval. Beside a forecast it shows what a
  // mean alone would hide: values that left the forecast interval.
  const inputBands: LineSeriesOption[] = detectorInputs.flatMap((series, index) => series.range
    ? bandSeries(series.id, series.range, palette[index % palette.length]!, inputsPane, .1) : []);
  const inputSeries: LineSeriesOption[] = detectorInputs.map((series, index) => ({
    id: series.id,
    name: series.name,
    type: "line",
    xAxisIndex: inputsPane,
    yAxisIndex: inputsPane,
    data: series.data,
    showSymbol: series.data.length === 1,
    symbolSize: 4,
    connectNulls: false,
    lineStyle: { color: palette[index % palette.length], width: 1.5 },
    itemStyle: { color: palette[index % palette.length] },
    emphasis: { disabled: true },
    animation: false,
    ...(index === 0 && dayBreaks.length ? { markLine: dayBreakLine } : {}),
  }));
  // What a forecaster step expected of its feature: a dashed line in the feature's colour,
  // and the interval around it as a band. The band is two stacked lines, the lower bound
  // and the width above it, so only the space between the bounds is filled.
  const forecastSeries: LineSeriesOption[] = detectorInputs.flatMap((series, index) => {
    const forecast = series.forecast;
    if (!forecast?.length) return [];
    const key = series.id.slice("input:".length);
    const color = palette[index % palette.length];
    const bound = {
      type: "line" as const,
      xAxisIndex: inputsPane,
      yAxisIndex: inputsPane,
      stack: `forecast-band:${key}`,
      stackStrategy: "all" as const,
      showSymbol: false,
      connectNulls: false,
      silent: true,
      lineStyle: { opacity: 0 },
      emphasis: { disabled: true },
      animation: false,
    };
    return [
      {
        id: `forecast:${key}`,
        name: `${series.name} forecast`,
        type: "line",
        xAxisIndex: inputsPane,
        yAxisIndex: inputsPane,
        data: forecast,
        encode: { x: 0, y: 1 },
        showSymbol: forecast.length === 1,
        symbolSize: 4,
        connectNulls: false,
        lineStyle: { color, width: 1, type: "dashed" },
        itemStyle: { color },
        emphasis: { disabled: true },
        animation: false,
      },
      ...(forecast.some(([, , lower]) => lower !== null) ? [
        { ...bound, id: `forecast-band:${key}:lower`, data: forecast.map(([time, , lower]) => [time, lower]) },
        { ...bound, id: `forecast-band:${key}:width`, areaStyle: { color, opacity: 0.15 },
          data: forecast.map(([time, , lower, upper]) => [time, lower === null || upper === null ? null : upper - lower]) },
      ] : []),
    ];
  });
  const inputsLegend: LegendComponentOption | undefined = detectorInputs.length && compact ? {
    id: "detector-inputs-legend",
    type: "scroll",
    data: detectorInputs.map(series => series.name),
    top: Number(grid[inputsPane]?.top ?? 0) - 22,
    right: monitoring ? 18 : 16,
    width: "60%",
    icon: "roundRect",
    itemWidth: 12,
    itemHeight: 3,
    textStyle: { color: colors.foreground, fontSize: 12 },
    pageTextStyle: { color: colors.mutedForeground },
  } : undefined;

  const evaluatedForecastSeries = forecasts.flatMap((forecast, index) => {
    const readingPane = model.readings.findIndex(reading => reading.inputKey === forecast.readingId);
    return buildForecastChartSeries(forecast, readingPane < 0 ? inputsPane : readingPane,
      panes.indexOf(`residual:${forecast.id}`), palette[index % palette.length]!, colors.outsideInterval ?? "#b45309",
      colors.mutedForeground);
  });

  const ruledPanes = new Set<number>();
  const secondarySeries: LineSeriesOption[] = model.secondarySeries.flatMap((series) => {
    const paneIndex = panes.indexOf(series.pane);
    const line = buildDetectionSeriesOption(
      series,
      paneIndex,
      colors,
      (time) => formatChartTime(time, timeZone, "tooltip"),
      formatNumber,
    );
    reach.set(series.id, getPauseLimit(series.data.flatMap(point => point.observation ? [point.value[0]] : [])));
    dots.push(...loneDots(series.id, series.name, series.data.map(point => point.value), colors.mutedForeground, paneIndex, 5, true));
    if (dayBreaks.length && !ruledPanes.has(paneIndex)) {
      ruledPanes.add(paneIndex);
      line.markLine = dayBreakLine;
    }
    // An alarm a Mute alarms step held back: an open dot over the line.
    const muted = series.data.flatMap(point => point.observation?.alarmMuted && point.value[1] !== null ? [{
      name: "Muted alarm", coord: [point.value[0], point.value[1]], symbol: "circle", symbolSize: 6,
      itemStyle: { color: colors.popover, borderColor: alarmColor, borderWidth: 1 },
    }] : []);
    line.markPoint = { ...line.markPoint, data: [...(line.markPoint?.data ?? []), ...muted] };
    // The alarm runs through every pane as the same band, so the score and the reading line up by eye.
    // A single alarmed result has no band, so its onset rule alone marks it.
    const episodes = alarmEpisodes([series]);
    const lasting = episodes.filter(([start, end]) => end > start);
    if (episodes.length) line.markLine = { ...dayBreakLine, data: [...(line.markLine ? dayBreaks : []),
      ...episodes.map(([start]) => ({ xAxis: start, lineStyle: { color: alarmColor, width: 1, opacity: 0.55, type: "solid" as const } }))] };
    if (lasting.length) line.markArea = { silent: true, animation: false, label: { show: false }, z: 0,
      itemStyle: { color: colors.alarmFill ?? "rgba(220, 38, 38, 0.12)" }, data: lasting.map(([start, end]) => [{ xAxis: start }, { xAxis: end }]) };
    return [line, buildThresholdSeriesOption(series, paneIndex, colors.mutedForeground),
      ...buildExcursionSeries(series, paneIndex, colors)];
  });

  // A numeric reading names the value under the pointer on its own axis; a boolean's two levels need no rule.
  const valueCrosshair = { lineColor: colors.mutedForeground, labelColor: colors.popoverForeground, labelBackground: colors.popover, labelBorder: colors.border,
    panes: model.readings.flatMap((reading, index) => (reading.valueType ?? "number") === "number" ? [{
      gridIndex: index, yAxisId: `${reading.id}-values`, reach: reach.get(reading.id) ?? Number.POSITIVE_INFINITY, format: formatNumber,
      points: displays[index]?.map(point => point.value) ?? reading.data }] : []) };
  // Plain numeric readings are already named on the time and value axes; keep the floating box
  // only when hovering adds detail the axes cannot show (interval min–max, scores, forecasts,
  // detector inputs, pending samples, or boolean states without a value crosshair).
  const hasAxisTooltipContent =
    model.readings.some((reading, index) =>
      (reading.valueType ?? "number") !== "number"
      || displays[index]?.some(point => point.summary !== undefined))
    || pendingTelemetrySeries.length > 0
    || detectorInputs.length > 0
    || forecasts.length > 0
    || model.secondarySeries.length > 0;

  return {
    valueCrosshair,
    backgroundColor: "transparent",
    animation: false,
    aria: { enabled: true, description: accessibleDescription },
    color: [...model.readings.map(reading => reading.color), colors.primary],
    grid: grid.map((pane) => ({ ...pane, outerBoundsMode: "none" })),
    legend: compact ? inputsLegend ?? { show: false } : {
      id: "telemetry-legend",
      type: "scroll",
      top: 10,
      left: 18,
      right: 18,
      textStyle: { color: colors.foreground, fontSize: 12 },
      pageTextStyle: { color: colors.mutedForeground },
    },
    axisPointer: {
      link: [{ xAxisIndex: "all" }],
      lineStyle: { color: colors.mutedForeground, type: "solid", width: 1, opacity: 0.55 },
      // Framed like the value label the reading panes draw beside it.
      label: {
        color: colors.popoverForeground,
        backgroundColor: colors.popover,
        borderColor: colors.border,
        borderWidth: 1,
      },
    },
    tooltip: {
      trigger: "axis",
      showContent: hasAxisTooltipContent,
      renderMode: "richText",
      confine: true,
      appendToBody: false,
      backgroundColor: colors.popover,
      borderColor: colors.border,
      borderRadius: 4,
      padding: [10, 12],
      shadowBlur: 18,
      shadowOffsetY: 6,
      shadowColor: "rgba(0, 0, 0, 0.16)",
      textStyle: { color: colors.popoverForeground, fontSize: 12, lineHeight: 18 },
      axisPointer: { type: "line" },
      formatter: (params: unknown) => withRationale(
        (forecasts.length ? formatForecastTooltip(params,
          time => formatChartTime(time, timeZone, "tooltip"), formatForecastValue, model.intervalLabel ?? "Calibrated interval") : undefined)
          ?? (monitoring ? formatMonitoringObservationTooltip(params, model.readings,
          time => formatChartTime(time, timeZone, "tooltip"), formatNumber) : undefined)
          ?? formatTelemetryTooltip(params, timeZone, units, reach, means), model.rationale),
    },
    xAxis,
    yAxis: [
      ...model.readings.map((reading, index) => ({
        id: `${reading.id}-values`,
        type: "value" as const,
        scale: true,
        boundaryGap: ["10%", "10%"] as [string, string],
        // The breathing room under the lowest value must not invent a negative scale.
        min: nonNegativeFloor,
        ...(reading.valueType === "boolean" ? { scale: false, min: 0, max: 1, interval: 1 } : {}),
        ...(compact ? { splitNumber: 4 } : {}),
        gridIndex: index,
        ...(compact && !monitoring ? {} : { name: reading.unit ? `${reading.name} (${reading.unit})` : reading.name }),
        nameTextStyle: { color: monitoring ? reading.color : colors.mutedForeground, fontSize: 12, align: "left" as const,
          ...(monitoring ? { overflow: "truncate" as const, width: 220 } : {}) },
        axisLabel: { color: colors.mutedForeground, fontSize: 12, formatter: formatTick(compactAxis([
          ...reading.data.map(([, value]) => value),
          ...(displays[index] ?? []).flatMap(point => [point.value[1], point.summary?.minimum, point.summary?.maximum]),
        ])) },
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: quietRule,
      })),
      ...(hasInputsPane
        ? [
            {
              id: "detector-input-values",
              type: "value" as const,
              scale: true,
              boundaryGap: ["10%", "10%"] as [string, string],
              min: nonNegativeFloor,
              ...(compact ? { splitNumber: 3 } : {}),
              gridIndex: inputsPane,
              name: forecasts.length ? "Transformed / unassociated features" : "Detector inputs",
              nameTextStyle: { color: colors.mutedForeground, fontSize: 12, align: "left" as const },
              axisLabel: { color: colors.mutedForeground, fontSize: 12,
                formatter: formatTick(compactAxis(detectorInputs.flatMap(series => series.data.map(([, value]) => value)))),
                hideOverlap: true },
              axisLine: { show: false },
              axisTick: { show: false },
              splitLine: quietRule,
            },
          ]
        : []),
      ...residualForecasts.map(forecast => ({
        id: `residual-values:${forecast.id}`, type: "value" as const, scale: true,
        min: ({ min }: { min: number }) => Math.min(0, min),
        max: ({ max }: { max: number }) => Math.max(0, max),
        gridIndex: panes.indexOf(`residual:${forecast.id}`), splitNumber: 3,
        name: `Residual · ${forecast.name}`,
        nameTextStyle: { color: colors.mutedForeground, fontSize: 12, align: "left" as const,
          overflow: "truncate" as const, width: 260 },
        axisLabel: { color: colors.mutedForeground, fontSize: 12, formatter: formatTick(), hideOverlap: true },
        axisLine: { show: false }, axisTick: { show: false },
        splitLine: quietRule,
      })),
      ...(hasStaticPane
        ? [
            {
              id: "restarted-martingale-values",
              type: "log" as const,
              logBase: 10,
              min: boundsByPane.get("static")?.minimum,
              max: boundsByPane.get("static")?.maximum,
              gridIndex: panes.indexOf("static"),
              name: "Sequential evidence (log)",
              nameTextStyle: { color: colors.mutedForeground, fontSize: 12, align: "left" as const },
              axisLabel: {
                color: colors.mutedForeground,
                fontSize: 12,
                formatter: labelWithin(boundsByPane.get("static"), (value) => value.toPrecision(2)),
              },
              axisLine: { show: false },
              axisTick: { show: false },
              splitLine: quietRule,
            },
          ]
        : []),
      ...(hasAdaptivePane
        ? [
            {
              id: "adaptive-score-values",
              // Measured against its threshold, half and double the threshold lie equally far from it.
              ...(relativeScore ? { type: "log" as const, logBase: 2 } : { type: "value" as const, scale: true }),
              min: boundsByPane.get("adaptive")?.minimum,
              max: boundsByPane.get("adaptive")?.maximum,
              gridIndex: panes.indexOf("adaptive"),
              name: relativeScore ? "Anomaly score, relative to its threshold" : monitoring ? model.secondarySeries.find(series => series.pane === "adaptive")?.name : "Adaptive anomaly score",
              nameTextStyle: { color: colors.mutedForeground, fontSize: 12, align: "left" as const },
              axisLabel: { color: colors.mutedForeground, fontSize: 12,
                formatter: relativeScore ? (value: number) => value === 1 ? "Threshold" : `${formatNumber(value)}×` : labelWithin(boundsByPane.get("adaptive"), formatTick()), hideOverlap: true },
              axisLine: { show: false },
              axisTick: { show: false },
              splitLine: quietRule,
            },
          ]
        : []),
    ],
    dataZoom: [
      {
        id: "telemetry-inside-zoom",
        type: "inside",
        ...(compact ? { throttle: 50 } : {}),
        xAxisIndex: xAxisIndices,
        filterMode: "none",
        ...(domain ? { rangeMode: ["value", "value"] as ["value", "value"] } : {}),
        zoomOnMouseWheel: "ctrl",
        moveOnMouseWheel: compact ? "shift" : true,
        moveOnMouseMove: true,
        preventDefaultMouseMove: true,
        ...dataZoomRange,
      },
      {
        id: "telemetry-slider-zoom",
        type: "slider",
        ...(compact ? { throttle: 50, moveHandleSize: 0 } : {}),
        xAxisIndex: xAxisIndices,
        filterMode: "none",
        ...(domain ? { rangeMode: ["value", "value"] as ["value", "value"] } : {}),
        bottom: 8,
        height: compact ? 26 : 18,
        showDetail: false,
        brushSelect: false,
        borderColor: "transparent",
        borderRadius: 4,
        backgroundColor: colors.muted,
        fillerColor: chartColor.modifyAlpha(colors.primary, 0.07) ?? colors.muted,
        handleIcon: "path://M-1,-8h2a1,1 0 0 1 1,1v14a1,1 0 0 1 -1,1h-2a1,1 0 0 1 -1,-1v-14a1,1 0 0 1 1,-1z",
        handleSize: "70%",
        handleStyle: { color: colors.primary, borderColor: colors.primary, borderWidth: 0 },
        moveHandleStyle: { color: colors.border },
        emphasis: {
          handleStyle: { color: colors.popover, borderColor: colors.primary },
          moveHandleStyle: { color: colors.primary },
        },
        dataBackground: {
          lineStyle: { color: colors.mutedForeground, opacity: 0.35, width: 1 },
          areaStyle: { color: colors.mutedForeground, opacity: 0.08 },
        },
        selectedDataBackground: {
          lineStyle: { color: model.readings[0]?.color ?? colors.primary, opacity: 0.6, width: 1 },
          areaStyle: { color: model.readings[0]?.color ?? colors.primary, opacity: 0.06 },
        },
        ...dataZoomRange,
      },
    ],
    series: [
      ...telemetrySeries,
      ...historyBands,
      ...pendingTelemetrySeries,
      ...inputBands,
      ...inputSeries,
      ...forecastSeries,
      ...evaluatedForecastSeries,
      ...secondarySeries,
      ...dots,
    ],
  };
};
