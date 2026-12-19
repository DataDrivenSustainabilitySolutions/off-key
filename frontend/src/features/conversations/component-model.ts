import type { LibraryComponentView, ReplayView } from "@/types/api.generated";
import { LOCALE } from "@/lib/locale";
import type { ChartPoint } from "../dojo/model";

/** One port or setting as a card shows it. Every word comes from the component itself. */
export type CardLine = { name: string; detail: string; description: string };

/** What a component says about itself, read defensively: the card is the author's claim, not a checked shape. */
export type Card = {
  title: string;
  description: string;
  role: string;
  inputs: CardLine[];
  outputs: CardLine[];
  settings: CardLine[];
};

const text = (value: unknown) => typeof value === "string" ? value : "";
const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
const list = (value: unknown): unknown[] => Array.isArray(value) ? value : [];

function settingDetail(kind: Record<string, unknown>): string {
  const [name, spec] = Object.entries(kind)[0] ?? [];
  if (!name) return "";
  const range = record(spec);
  const shown = (value: unknown) => typeof value === "number" || typeof value === "boolean" || typeof value === "string"
    ? String(value) : "";
  if (name === "choice") return `one of ${list(range.options).map(shown).join(", ")}; default ${shown(range.default)}`;
  if (name === "boolean") return `yes or no; default ${shown(range.default) === "true" ? "yes" : "no"}`;
  const bounds = [range.min, range.max].every(value => typeof value === "number")
    ? ` from ${shown(range.min)} to ${shown(range.max)}` : "";
  return `${name}${bounds}; default ${shown(range.default)}`;
}

export function readCard(value: unknown): Card | null {
  const card = record(value);
  if (!Object.keys(card).length) return null;
  const port = (item: unknown): CardLine => {
    const fields = record(item);
    return { name: text(fields.name), detail: text(fields.type), description: text(fields.description) };
  };
  return {
    title: text(card.title),
    description: text(card.description),
    role: text(card.role),
    inputs: list(card.inputs).map(port),
    outputs: list(card.outputs).map(port),
    settings: list(card.settings).map(item => {
      const fields = record(item);
      return { name: text(fields.name), detail: settingDetail(record(fields.kind)), description: text(fields.description) };
    }),
  };
}

export const STAGES: Record<LibraryComponentView["stage"], string> = {
  draft: "Draft: no replay has run every tick yet",
  tested: "Tested: ran every tick of a replay",
  reviewed: "Reviewed",
  live: "Live",
};

/** Where a version may run, by its stage, so a member knows how far to trust it. */
export function reachLine(component: Pick<LibraryComponentView, "stage" | "reviewed_for">): string {
  if (component.stage === "live") return "Live monitors may use it.";
  if (component.stage === "reviewed") return `A review let it into ${component.reviewed_for.join(" and ") || "monitors"}.`;
  return "It runs only in the sealed sandbox. Using it in a monitor needs a review first.";
}

/** Lowest and highest value per time bucket, drawn as both points so the line keeps its spikes. */
export function envelope(buckets: ReadonlyArray<readonly [number, number, number]>): ChartPoint[] {
  return buckets.flatMap(([time, low, high]) => low === high ? [[time, low] as ChartPoint] : [[time, low] as ChartPoint, [time, high] as ChartPoint]);
}

const NUMBER = new Intl.NumberFormat(LOCALE);
const PERCENT = new Intl.NumberFormat(LOCALE, { style: "percent", maximumFractionDigits: 1 });

/** Fuel per tick in words: what a tick usually burns, its worst and how close that came to the budget. */
export function fuelLine(fuel: NonNullable<ReplayView["summary"]["fuel"]>): string {
  const share = fuel.budget > 0 ? ` (${PERCENT.format(fuel.max / fuel.budget)} of the ${NUMBER.format(fuel.budget)} a tick may burn)` : "";
  return `Fuel per tick: median ${NUMBER.format(fuel.median)}, 99th percentile ${NUMBER.format(fuel.p99)}, most ${NUMBER.format(fuel.max)}${share}.`;
}

export function firedLine(count: number): string {
  if (count === 0) return "It never fired.";
  return count === 1 ? "It fired once." : `It fired ${NUMBER.format(count)} times.`;
}

export const ticksLine = (ticks: number) => ticks === 1 ? "1 tick" : `${NUMBER.format(ticks)} ticks`;
