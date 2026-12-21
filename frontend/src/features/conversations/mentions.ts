import type { LibraryComponentSummary, Reference, SavedGraphSummary } from "@/types/api.generated";
import type { DatasetSummary } from "@/types/dojo.generated";
import type { ActiveService } from "@/types/monitoring";

export type MentionKind =
  | "health"
  | "monitor"
  | "component"
  | "graph"
  | "dataset"
  | "device"
  | "group"
  | "broker"
  | "reading";

export type MentionItem = {
  id: string;
  kind: MentionKind;
  /** Single-token handle inserted after `@`, e.g. `slow-drift`, `oven-guard`, or `plant-b/supply_temp`. */
  handle: string;
  label: string;
  subtitle?: string;
  readingId?: string;
  refId?: string;
};

export type ActiveMention = {
  start: number;
  end: number;
  query: string;
};

type NamedEntity = {
  id: string;
  label: string;
};

const MENTION_PATTERN = /(^|[\s(])@([A-Za-z0-9_.:/-]*)$/;
const PREFIX_KIND: Record<string, MentionKind> = {
  health: "health",
  mon: "monitor",
  monitor: "monitor",
  comp: "component",
  component: "component",
  graph: "graph",
  ds: "dataset",
  dataset: "dataset",
  dev: "device",
  device: "device",
  grp: "group",
  group: "group",
  broker: "broker",
  reading: "reading",
};

const KIND_PREFIX: Record<MentionKind, string> = {
  health: "health",
  monitor: "mon",
  component: "comp",
  graph: "graph",
  dataset: "ds",
  device: "dev",
  group: "grp",
  broker: "broker",
  reading: "reading",
};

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

const slugHandle = (name: string, fallback: string) =>
  name.trim().toLowerCase().replace(/\s+/g, "-").replace(/[^a-z0-9_./-]/g, "") || fallback;

function uniqueHandle(desired: string, kind: MentionKind, used: Set<string>): string {
  if (!used.has(desired)) {
    used.add(desired);
    return desired;
  }
  const prefixed = `${KIND_PREFIX[kind]}:${desired}`;
  if (!used.has(prefixed)) {
    used.add(prefixed);
    return prefixed;
  }
  for (let n = 2; ; n += 1) {
    const candidate = `${prefixed}-${n}`;
    if (!used.has(candidate)) {
      used.add(candidate);
      return candidate;
    }
  }
}

export type MentionSources = {
  monitors?: ActiveService[];
  components?: LibraryComponentSummary[];
  graphs?: SavedGraphSummary[];
  datasets?: DatasetSummary[];
  devices?: NamedEntity[];
  groups?: NamedEntity[];
  brokers?: NamedEntity[];
  readings?: NamedEntity[];
};

/** Combine system health, monitors, built components, saved graphs, datasets, and catalogue entities. */
export function buildMentionItems(sources: MentionSources): MentionItem[] {
  const used = new Set<string>();
  const items: MentionItem[] = [];

  items.push({
    id: "health:current",
    kind: "health",
    handle: uniqueHandle("health", "health", used),
    label: "System health",
    subtitle: "Active monitors, silent devices, recent alarms",
    refId: "current",
  });

  for (const item of sources.monitors ?? []) {
    const label = item.display_name || item.id;
    items.push({
      id: `monitor:${item.id}`,
      kind: "monitor",
      handle: uniqueHandle(slugHandle(label, item.id), "monitor", used),
      label,
      subtitle: item.shadow ? "Shadow monitor" : "Live monitor",
      refId: item.id,
    });
  }

  const latestByName = new Map<string, LibraryComponentSummary>();
  for (const item of sources.components ?? []) {
    if (item.build_state !== "built") continue;
    const prev = latestByName.get(item.name);
    if (!prev || item.version > prev.version) latestByName.set(item.name, item);
  }
  for (const item of latestByName.values()) {
    items.push({
      id: `component:${item.id}`,
      kind: "component",
      handle: uniqueHandle(item.name, "component", used),
      label: item.title || item.name,
      subtitle: `v${item.version} · ${item.stage}`,
      refId: item.id,
    });
  }

  for (const item of sources.graphs ?? []) {
    items.push({
      id: `graph:${item.id}`,
      kind: "graph",
      handle: uniqueHandle(slugHandle(item.name, item.id), "graph", used),
      label: item.name,
      subtitle: "Saved graph",
      refId: item.id,
    });
  }

  for (const item of sources.datasets ?? []) {
    items.push({
      id: `dataset:${item.id}`,
      kind: "dataset",
      handle: uniqueHandle(slugHandle(item.name, item.id), "dataset", used),
      label: item.name,
      subtitle: `${item.series_count} series`,
      refId: item.id,
    });
  }

  for (const item of sources.devices ?? []) {
    items.push({
      id: `device:${item.id}`,
      kind: "device",
      handle: uniqueHandle(item.id, "device", used),
      label: item.label,
      subtitle: "Device",
      refId: item.id,
    });
  }

  for (const item of sources.groups ?? []) {
    items.push({
      id: `group:${item.id}`,
      kind: "group",
      handle: uniqueHandle(item.id, "group", used),
      label: item.label,
      subtitle: "Group",
      refId: item.id,
    });
  }

  for (const item of sources.brokers ?? []) {
    items.push({
      id: `broker:${item.id}`,
      kind: "broker",
      handle: uniqueHandle(item.id, "broker", used),
      label: item.label,
      subtitle: "Broker",
      refId: item.id,
    });
  }

  for (const item of sources.readings ?? []) {
    items.push({
      id: `reading:${item.id}`,
      kind: "reading",
      handle: uniqueHandle(item.id, "reading", used),
      label: item.label,
      subtitle: item.id,
      readingId: item.id,
    });
  }

  return items;
}

/** Filter and rank mention suggestions for the current `@query`, supporting `kind:` prefixes. */
export function filterMentions(items: MentionItem[], query: string, limit = 10): MentionItem[] {
  const raw = query.trim().toLowerCase();
  if (!raw) return items.slice(0, limit);
  const colon = raw.indexOf(":");
  const prefixKind = colon > 0 ? PREFIX_KIND[raw.slice(0, colon)] : undefined;
  const pool = prefixKind ? items.filter(item => item.kind === prefixKind) : items;
  const needle = prefixKind ? raw.slice(colon + 1) : raw;
  if (!needle) return pool.slice(0, limit);

  const scored: Array<{ rank: number; item: MentionItem }> = [];
  for (const item of pool) {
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

function extractTokens(text: string): Set<string> {
  const tokens = new Set<string>();
  for (const match of text.matchAll(/(?:^|[\s(])@([A-Za-z0-9_.:/-]+)/g)) {
    if (match[1]) tokens.add(match[1]);
  }
  return tokens;
}

/** Collect reading IDs explicitly referenced via `@<reading-id>` in a message. */
export function referencedReadingIds(text: string, items: MentionItem[], limit = 64): string[] {
  const tokens = extractTokens(text);
  const found: string[] = [];
  const seen = new Set<string>();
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

/** Collect structured non-reading app references explicitly mentioned via `@handle`. */
export function referencedEntities(text: string, items: MentionItem[], limit = 32): Reference[] {
  const tokens = extractTokens(text);
  const found: Reference[] = [];
  const seen = new Set<string>();
  for (const item of items) {
    if (item.kind === "reading" || !item.refId) continue;
    const key = `${item.kind}:${item.refId}`;
    if (seen.has(key)) continue;
    if (tokens.has(item.handle)) {
      seen.add(key);
      found.push({ kind: item.kind, id: item.refId, label: item.label });
      if (found.length >= limit) break;
    }
  }
  return found;
}

const MAX_ID = 200;
const validId = (value: string | null) => Boolean(value && value.length > 0 && value.length <= MAX_ID);

/** Extract pre-attached references passed via `/chat?...` query params from other screens. */
export function parseInitialReferences(params: URLSearchParams): Reference[] {
  const refs: Reference[] = [];
  const seen = new Set<string>();
  const start = params.get("start");
  const end = params.get("end");
  const labelParam = params.get("label");
  const windowFields = {
    ...(start && start.length <= 64 ? { start } : {}),
    ...(end && end.length <= 64 ? { end } : {}),
  };

  const add = (kind: Reference["kind"], id: string | null, fallbackLabel?: string) => {
    if (!validId(id)) return;
    const key = `${kind}:${id}`;
    if (seen.has(key)) return;
    seen.add(key);
    refs.push({
      kind,
      id: id!,
      ...(fallbackLabel ? { label: fallbackLabel } : {}),
      ...windowFields,
    });
  };

  const pairs: Array<[string, Reference["kind"]]> = [
    ["monitor", "monitor"],
    ["dataset", "dataset"],
    ["component", "component"],
    ["saved", "graph"],
    ["device", "device"],
    ["group", "group"],
    ["broker", "broker"],
    ["alarm", "alarm"],
  ];

  for (const [param, kind] of pairs) {
    for (const id of params.getAll(param)) {
      add(kind, id, labelParam && refs.length === 0 ? labelParam : undefined);
    }
  }
  if (params.get("health") === "1") {
    add("health", "current", "System health");
  }
  return refs.slice(0, 32);
}

/** Merge two lists of references without duplicates by `kind:id`. */
export function mergeReferences(primary: Reference[], secondary: Reference[], limit = 32): Reference[] {
  const merged: Reference[] = [];
  const seen = new Set<string>();
  for (const item of [...primary, ...secondary]) {
    const key = `${item.kind}:${item.id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    merged.push(item);
    if (merged.length >= limit) break;
  }
  return merged;
}
