import type { LibraryComponentSummary, SavedGraphSummary } from "@/types/api.generated";

export type MentionKind = "component" | "graph" | "reading";

export type MentionItem = {
  id: string;
  kind: MentionKind;
  /** Single-token handle inserted after `@`, e.g. `slow-drift` or `plant-b/supply_temp`. */
  handle: string;
  label: string;
  subtitle?: string;
  readingId?: string;
};

export type ActiveMention = {
  start: number;
  end: number;
  query: string;
};

export type ReadingSummary = {
  id: string;
  label: string;
};

const MENTION_PATTERN = /(^|[\s(])@([A-Za-z0-9_./-]*)$/;

/** Find an active `@query` right before the cursor, or null when not editing a mention. */
export function findActiveMention(text: string, cursor: number): ActiveMention | null {
  const head = text.slice(0, Math.max(0, Math.min(cursor, text.length)));
  const match = MENTION_PATTERN.exec(head);
  if (!match) return null;
  const query = match[2] ?? "";
  const atOffset = head.length - query.length - 1;
  return { start: atOffset, end: head.length, query };
}

/** Replace the active `@query` with `@handle ` and return the updated string and cursor index. */
export function applyMention(text: string, active: ActiveMention, item: MentionItem): { text: string; cursor: number } {
  const inserted = `@${item.handle} `;
  const next = `${text.slice(0, active.start)}${inserted}${text.slice(active.end)}`;
  return { text: next, cursor: active.start + inserted.length };
}

const graphHandle = (name: string) => name.trim().replace(/\s+/g, "-").replace(/[^A-Za-z0-9_./-]/g, "") || "graph";

/** Combine built library components (latest per name), saved graphs, and catalogue readings. */
export function buildMentionItems(
  components: LibraryComponentSummary[],
  graphs: SavedGraphSummary[],
  readings: ReadingSummary[],
): MentionItem[] {
  const latestByName = new Map<string, LibraryComponentSummary>();
  for (const item of components) {
    if (item.build_state !== "built") continue;
    const prev = latestByName.get(item.name);
    if (!prev || item.version > prev.version) latestByName.set(item.name, item);
  }
  const componentItems: MentionItem[] = [...latestByName.values()].map(item => ({
    id: `component:${item.id}`,
    kind: "component",
    handle: item.name,
    label: item.title || item.name,
    subtitle: `v${item.version} · ${item.stage}`,
  }));
  const graphItems: MentionItem[] = graphs.map(item => ({
    id: `graph:${item.id}`,
    kind: "graph",
    handle: graphHandle(item.name),
    label: item.name,
    subtitle: "Saved graph",
  }));
  const readingItems: MentionItem[] = readings.map(item => ({
    id: `reading:${item.id}`,
    kind: "reading",
    handle: item.id,
    label: item.label,
    subtitle: item.id,
    readingId: item.id,
  }));
  return [...componentItems, ...graphItems, ...readingItems];
}

/** Filter and rank mention suggestions for the current `@query`. */
export function filterMentions(items: MentionItem[], query: string, limit = 8): MentionItem[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return items.slice(0, limit);
  const scored: Array<{ rank: number; item: MentionItem }> = [];
  for (const item of items) {
    const handle = item.handle.toLowerCase();
    const label = item.label.toLowerCase();
    const sub = (item.subtitle ?? "").toLowerCase();
    if (handle.startsWith(needle)) scored.push({ rank: 0, item });
    else if (label.startsWith(needle)) scored.push({ rank: 1, item });
    else if (handle.includes(needle) || label.includes(needle) || sub.includes(needle)) scored.push({ rank: 2, item });
  }
  scored.sort((a, b) => a.rank - b.rank);
  return scored.slice(0, limit).map(entry => entry.item);
}

/** Collect reading IDs explicitly referenced via `@<reading-id>` in a message. */
export function referencedReadingIds(text: string, items: MentionItem[], limit = 64): string[] {
  const found: string[] = [];
  const seen = new Set<string>();
  const tokens = new Set<string>();
  for (const match of text.matchAll(/(?:^|[\s(])@([A-Za-z0-9_./-]+)/g)) {
    if (match[1]) tokens.add(match[1]);
  }
  for (const item of items) {
    if (!item.readingId || seen.has(item.readingId)) continue;
    if (tokens.has(item.handle)) {
      seen.add(item.readingId);
      found.push(item.readingId);
      if (found.length >= limit) break;
    }
  }
  return found;
}
