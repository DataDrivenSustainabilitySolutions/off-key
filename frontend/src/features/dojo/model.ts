import type { InputSlot, PipelineDefinition } from "@/types/pipelines.generated";
import type { DatasetSeriesView, LabelSuggestion, MethodMetrics, RunPromotion, RunSummary } from "@/types/dojo.generated";
import { templateHref } from "@/domain/monitoring/monitoringView";
import { dateTimeFormat, LOCALE } from "@/lib/locale";

const featureName = (label: string) =>
  label.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "reading";

export type ChartPoint = [number, number];

type Page<T, C> = { items: T[]; next_after?: C | null };

/** Read pages until the end or until ``limit`` items; ``truncated`` says which. */
export async function readPages<T, C>(fetch: (after: C | undefined) => Promise<Page<T, C>>, limit: number) {
  const items: T[] = [];
  let after: C | undefined;
  for (;;) {
    const page = await fetch(after);
    items.push(...page.items);
    if (page.next_after == null) return { items, truncated: false };
    if (items.length >= limit) return { items: items.slice(0, limit), truncated: true };
    after = page.next_after;
  }
}

/** Each input slot of a design, matched to a series of the dataset.
 *
 * A series named like the slot wins, then one with the slot's unit, then the
 * next series not used yet, so a design built on the same readings binds as is.
 */
export function suggestBindings(slots: InputSlot[], series: DatasetSeriesView[]): Record<string, string> {
  const used = new Set<string>();
  const bindings: Record<string, string> = {};
  const take = (slot: InputSlot, match: (item: DatasetSeriesView) => boolean) => {
    const found = series.find(item => !used.has(item.id) && match(item));
    if (!found) return false;
    used.add(found.id);
    bindings[slot.id] = found.id;
    return true;
  };
  const name = (value: string) => value.trim().toLocaleLowerCase();
  const pending = slots.filter(slot => !take(slot, item =>
    featureName(item.name) === slot.id || name(item.name) === name(slot.label)));
  const remaining = pending.filter(slot => !(slot.unit && take(slot, item => item.unit === slot.unit)));
  for (const slot of remaining) take(slot, () => true);
  return bindings;
}

export type Tone = "positive" | "warning" | "danger" | "neutral";

export function runState(run: Pick<RunSummary, "status" | "points_read" | "points_total">): { label: string; tone: Tone } {
  switch (run.status) {
    case "queued": return { label: "Waiting", tone: "neutral" };
    case "running": {
      const share = run.points_total ? Math.floor((run.points_read / run.points_total) * 100) : 0;
      return { label: `Running ${share}%`, tone: "neutral" };
    }
    case "succeeded": return { label: "Finished", tone: "positive" };
    case "failed": return { label: "Failed", tone: "danger" };
    case "cancelled": return { label: "Cancelled", tone: "neutral" };
  }
}

export const isActive = (run: Pick<RunSummary, "status">) => run.status === "queued" || run.status === "running";

/** What a run's results hold, which follows from the design's detection rule: p-values
 * and martingale evidence, or scores against a threshold. */
export const resultKindLabel = (kind: string) =>
  kind === "static_baseline" ? "Conformal alarm" : kind === "adaptive_stream" ? "Score threshold" : kind;

/** A duration in the largest unit that keeps it readable: 45 s, 12 min, 3.5 h, 2.1 d. */
export function formatDuration(seconds: number | null | undefined) {
  if (seconds == null) return "–";
  const round = (value: number) => (value >= 10 ? Math.round(value) : Math.round(value * 10) / 10).toLocaleString(LOCALE);
  if (seconds < 60) return `${round(seconds)} s`;
  if (seconds < 3600) return `${round(seconds / 60)} min`;
  if (seconds < 86_400) return `${round(seconds / 3600)} h`;
  return `${round(seconds / 86_400)} d`;
}

export const formatRate = (value: number | null | undefined) =>
  value == null ? "–" : `${Math.round(value * 100)} %`;

export const formatScore = (value: number | null | undefined) => value == null ? "–" : value.toFixed(3);

/** A share that is often below one percent: 0.25 %, 3.1 %, 42 %. */
export const formatShare = (value: number | null | undefined) =>
  value == null ? "–" : `${(value * 100).toLocaleString(LOCALE, { maximumSignificantDigits: 2 })} %`;

/** A design that alarms on a conformal martingale has no boundary on its scores to try other methods on. */
export function comparesCalibration(definition: Pick<PipelineDefinition, "nodes">) {
  const nodes = definition.nodes ?? [];
  return nodes.some(node => node.kind === "calibration") && !nodes.some(node => node.component === "policy.martingale");
}

/** Compared calibration methods, best first: most labels detected, then fewest false alarms
 * per day, then the shortest delay. A method that stopped early goes last. */
export function rankMethods(methods: MethodMetrics[]) {
  const key = (item: MethodMetrics) => [item.failed ? 1 : 0, -(item.detection_rate ?? -1),
    item.false_alarms_per_day ?? Infinity, item.median_delay_seconds ?? Infinity];
  return methods.map((item, index) => ({ item, index, key: key(item) })).sort((a, b) => {
    for (let position = 0; position < a.key.length; position += 1) {
      if (a.key[position] !== b.key[position]) return a.key[position]! < b.key[position]! ? -1 : 1;
    }
    return a.index - b.index;
  }).map(entry => entry.item);
}

export const formatPerDay = (value: number | null | undefined) =>
  value == null ? "–" : (value >= 10 ? Math.round(value) : Math.round(value * 100) / 100).toLocaleString(LOCALE);

const pad = (value: number) => String(value).padStart(2, "0");

/** An instant as the value of a datetime-local input, in the browser's zone. */
export function toLocalInput(value: string | number | Date) {
  const date = new Date(value);
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${
    pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** A datetime-local value back to an ISO instant; undefined when it is not one. */
export function fromLocalInput(value: string) {
  if (!value) return undefined;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

export function formatInstant(value: string | number | null | undefined) {
  if (value == null) return "–";
  return dateTimeFormat({ dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
}

export function formatSpan(start: string | null | undefined, end: string | null | undefined) {
  if (!start || !end) return "–";
  return `${formatInstant(start)} – ${formatInstant(end)}`;
}

const DAY_MS = 86_400_000;
const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString();

/** "Nov 16 – 23", "Dec 2, 2013 – Feb 19, 2014" or "Nov 23, 08:00 – 12:00": a span that fits a table cell. */
export function formatShortSpan(start: string | null | undefined, end: string | null | undefined, now = Date.now()) {
  if (!start || !end) return "–";
  const from = new Date(start), to = new Date(end), year = new Date(now).getFullYear();
  const withYear = from.getFullYear() !== year || to.getFullYear() !== year;
  return dateTimeFormat({
    month: "short", day: "numeric", ...(withYear && { year: "numeric" }),
    ...(sameDay(from, to) && { hour: "numeric", minute: "2-digit" }),
  }).formatRange(from, to);
}

/** "2 hours ago" within a day, then "Nov 16", with the year once it is not this year's. */
export function formatShortDate(value: string, now = Date.now()) {
  const date = new Date(value);
  const elapsed = now - date.getTime();
  if (elapsed >= 0 && elapsed < DAY_MS) {
    const relative = new Intl.RelativeTimeFormat(LOCALE, { numeric: "auto" });
    const minutes = Math.floor(elapsed / 60_000);
    return minutes < 1 ? "just now" : minutes < 60 ? relative.format(-minutes, "minute") : relative.format(-Math.floor(minutes / 60), "hour");
  }
  return dateTimeFormat({
    month: "short", day: "numeric", ...(date.getFullYear() !== new Date(now).getFullYear() && { year: "numeric" }),
  }).format(date);
}

export const runName = (run: Pick<RunSummary, "name" | "created_at">) => run.name || `Run of ${formatInstant(run.created_at)}`;

export const DATASET_TABS = [
  { id: "values", label: "Labels" },
  { id: "runs", label: "Runs" },
] as const;
export type DatasetTab = typeof DATASET_TABS[number]["id"];
export const datasetTab = (value: string | null): DatasetTab =>
  DATASET_TABS.find(item => item.id === value)?.id ?? "values";

/** Monitoring opens the new template with each slot's recorded reading suggested. */
export const monitoringHandOff = (promotion: RunPromotion) => templateHref(promotion.pipeline_id,
  Object.fromEntries(promotion.bindings.flatMap(item => item.reading_id ? [[item.slot_id, item.reading_id]] : [])));

/** The note a suggested label gets when it is added as it is. */
export function suggestionNote(item: Pick<LabelSuggestion, "alarm_count">) {
  return item.alarm_count === 1 ? "Recorded alarm" : `${item.alarm_count.toLocaleString(LOCALE)} recorded alarms`;
}

const FAULT_KINDS = ["step", "drift", "gain", "noise", "spike", "freeze", "gap", "out_of_range"] as const;

/** The faults written into a copy, by kind, such as "3: 2 step, 1 gap"; nothing for an original. */
export function injectedFaults(source: Record<string, unknown>): string | undefined {
  const faults = Array.isArray(source.faults) ? source.faults as { kind?: unknown }[] : [];
  if (!faults.length) return undefined;
  const counts = FAULT_KINDS.map(kind => [kind, faults.filter(item => item.kind === kind).length] as const)
    .filter(([, count]) => count > 0).map(([kind, count]) => `${count} ${kind}`);
  return `${faults.length}: ${counts.join(", ")}`;
}
