import type { LabelSuggestion } from "@/types/dojo.generated";
import { dateTimeFormat, LOCALE } from "@/lib/locale";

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
