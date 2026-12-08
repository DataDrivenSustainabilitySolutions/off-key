import { dateTimeFormat } from "@/lib/locale";
import type { HistoryPoint } from "@/types/telemetry-history";
import { forecastIntervalText } from "./detector-inputs";
import { observationLines } from "./monitoring-tooltip";
import type { TimeValue } from "./telemetry-data";
import { telemetryNumber } from "./telemetry-events";

/** Distinct from the reading colours, in light and dark. */
export const DEFAULT_SERIES_PALETTE = ["#2f6db3", "#c0562e", "#7a4fb0", "#2e8a57", "#a0711a", "#a43f74", "#3f8590", "#6b6b6b"];

const dateTimeFormatters = new Map<string, Intl.DateTimeFormat>();

const getDateTimeFormatter = (timeZone: string, detail: "axis" | "tooltip"): Intl.DateTimeFormat => {
  const key = `${timeZone}\u0000${detail}`;
  const cached = dateTimeFormatters.get(key);
  if (cached) return cached;

  const formatter = dateTimeFormat({
    timeZone,
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    timeZoneName: detail === "tooltip" ? "short" : undefined,
  });
  dateTimeFormatters.set(key, formatter);
  return formatter;
};

export const formatNumber = (value: number): string => {
  if (!Number.isFinite(value)) return String(value);
  if (value === 0) return "0";
  const abs = Math.abs(value);
  if (abs < 0.001 || abs >= 1e6) return value.toExponential(2);
  const fractionDigits = Math.max(0, 3 - Math.floor(Math.log10(abs)));
  const formatted = value.toFixed(fractionDigits);
  return formatted.includes(".")
    ? formatted.replace(/0+$/, "").replace(/\.$/, "")
    : formatted;
};

export const formatChartTime = (
  epochMilliseconds: number,
  timeZone: string,
  detail: "axis" | "tooltip" = "axis",
): string =>
  getDateTimeFormatter(timeZone, detail).format(epochMilliseconds);

type RangeFormat = Intl.DateTimeFormat & { formatRange?: (startMs: number, endMs: number) => string };

/** A span of time: the parts both ends share are named once, and so is the zone. */
const formatChartInterval = (startMs: number, endMs: number, timeZone: string): string => {
  const plain: RangeFormat = getDateTimeFormatter(timeZone, "axis");
  const zone = getDateTimeFormatter(timeZone, "tooltip").formatToParts(endMs)
    .find((part) => part.type === "timeZoneName")?.value;
  const span = plain.formatRange?.(startMs, endMs) ?? `${plain.format(startMs)} – ${plain.format(endMs)}`;
  return zone ? `${span} ${zone}` : span;
};

/** An alarm's tooltip ends with what the monitor watches and where it is known to be wrong. */
export const withRationale = (text: string, rationale?: { watches: string; limits: string }) =>
  rationale && /^Alarm: (active|muted)$/m.test(text) ? `${text}\nWatches: ${rationale.watches}\nLimits: ${rationale.limits}` : text;

type TooltipEntry = {
  seriesId?: unknown;
  seriesName?: unknown;
  value?: unknown;
  data?: unknown;
  axisValue?: unknown;
};

const readTimeValue = (value: unknown): TimeValue | undefined => {
  if (
    !Array.isArray(value) ||
    value.length < 2 ||
    value[1] === null ||
    !Number.isFinite(Number(value[0])) ||
    !Number.isFinite(Number(value[1]))
  ) {
    return undefined;
  }
  return [Number(value[0]), Number(value[1])];
};

const readObservationDetails = (data: unknown): { value: number | null; threshold: number | null; alarmActive: boolean; alarmMuted: boolean } | undefined => {
  if (typeof data !== "object" || data === null || !("observation" in data)) return undefined;
  const { observation } = data;
  if (typeof observation !== "object" || observation === null ||
      !("threshold" in observation) || !("alarmActive" in observation) ||
      typeof observation.alarmActive !== "boolean") return undefined;
  const { threshold, alarmActive } = observation;
  if (threshold !== null && (typeof threshold !== "number" || !Number.isFinite(threshold))) return undefined;
  const value = "value" in observation && typeof observation.value === "number" && Number.isFinite(observation.value) ? observation.value : null;
  return { value, threshold, alarmActive, alarmMuted: "alarmMuted" in observation && observation.alarmMuted === true };
};

const readSummary = (data: unknown): HistoryPoint | undefined =>
  typeof data === "object" && data !== null && "summary" in data ? (data as { summary?: HistoryPoint }).summary : undefined;

const readPeakCount = (data: unknown): number => typeof data === "object" && data !== null && "peak" in data
  ? (data as { peak?: { count: number } }).peak?.count ?? 1 : 1;

/** A range reads "0–10"; a minus sign beside the dash would not, so negative bounds read "-3 to -1". */
const formatRange = (minimum: number, maximum: number): string => minimum < 0 || maximum < 0
  ? `${formatNumber(minimum)} to ${formatNumber(maximum)}` : `${formatNumber(minimum)}–${formatNumber(maximum)}`;

/**
 * `reach` holds, per series id, how far from the pointer a point may lie and still
 * be named. The axis pointer offers the nearest point of every series, however
 * distant; a series only speaks where its line is drawn. `means` names the series
 * whose plain points are interval means.
 */
export const formatTelemetryTooltip = (
  params: unknown,
  timeZone: string,
  units: ReadonlyMap<string, string>,
  reach?: ReadonlyMap<string, number>,
  means?: ReadonlySet<string>,
): string => {
  const entries = (Array.isArray(params) ? params : [params]).filter(
    (entry): entry is TooltipEntry => typeof entry === "object" && entry !== null,
  ).filter((entry) => {
    const seriesId = String(entry.seriesId);
    // Bands and lone-sample dots only draw what their own line names.
    if (["forecast-band:", "history-band:", "history-dot:", "excursion:", "threshold:", "outside:"].some((prefix) => seriesId.startsWith(prefix))) return false;
    const value = readTimeValue(entry.value), limit = reach?.get(seriesId);
    const pointer = entry.axisValue === undefined ? NaN : Number(entry.axisValue);
    return !value || limit === undefined || !Number.isFinite(pointer) || Math.abs(value[0] - pointer) <= limit;
  });
  const firstValue = entries.map((entry) => readTimeValue(entry.value)).find(Boolean);
  if (!firstValue) return "";

  // Means share their interval, so it heads the tooltip once instead of following each reading.
  const interval = entries.map((entry) => readSummary(entry.data)).find((summary) => summary?.start && summary.end);
  const lines = [interval
    ? formatChartInterval(Date.parse(interval.start!), Date.parse(interval.end!), timeZone)
    : formatChartTime(firstValue[0], timeZone, "tooltip")];
  for (const entry of entries) {
    const value = readTimeValue(entry.value);
    if (!value || typeof entry.seriesName !== "string") continue;
    const seriesId = typeof entry.seriesId === "string" ? entry.seriesId : "";
    const unit = units.get(entry.seriesName);
    const summary = readSummary(entry.data);
    // A recorded value keeps its digits; a mean has none of its own to keep.
    const observation = readObservationDetails(entry.data);
    // A score drawn against its threshold still reads as the score the detector gave.
    const shown = observation?.value ?? value[1];
    const formattedValue = unit && !summary ? telemetryNumber.format(shown) : formatNumber(shown);
    const forecast = seriesId.startsWith("forecast:") ? forecastIntervalText(entry.value, formatNumber) : "";
    const peak = readPeakCount(entry.data);
    lines.push(`${entry.seriesName}: ${formattedValue}${unit ? ` ${unit}` : ""}${summary || means?.has(seriesId) ? " (mean)" : ""}${peak > 1 ? ` (highest of ${peak})` : ""}${forecast}`);
    if (summary) lines.push(`Min–max: ${formatRange(summary.minimum!, summary.maximum!)}${unit ? ` ${unit}` : ""} · ${summary.count} readings`);
    if (observation) {
      lines.push(...observationLines(observation, formatNumber));
    }
  }
  return lines.join("\n");
};
