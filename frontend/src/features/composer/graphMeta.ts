import libraryText from "./fixtures/library.json?raw";
import { hasWaitingReview, stageLabel } from "./curation";
import { parseGraph, type Graph, type Library, type LibraryEntry } from "./graph";
import type { Positions } from "./layout";

export const BUILT_IN_ENTRIES = JSON.parse(libraryText) as LibraryEntry[];

/** Download a component graph document as `.graph.json`. */
export function downloadGraphJson(graph: Graph, titleOverride?: string) {
  const title = (titleOverride ?? graph.title).trim();
  const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "graph";
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(graph, null, 2)}\n`], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${slug}.graph.json`;
  link.click();
  URL.revokeObjectURL(url);
}

/** Safely parse an unknown wire object into a validated `aberration.graph/1` Graph, or null. */
export function tryParseGraph(value: unknown): Graph | null {
  if (!value || typeof value !== "object") return null;
  try {
    const parsed = parseGraph(JSON.stringify(value));
    const validInputs = parsed.inputs.every(item => item && typeof item === "object" && typeof item.id === "string");
    const validNodes = parsed.nodes.every(
      item => item && typeof item === "object" && typeof item.id === "string" && typeof item.component === "string",
    );
    const validWires = parsed.wires.every(
      item => item && typeof item === "object" && typeof item.from === "string" && typeof item.to === "string",
    );
    return validInputs && validNodes && validWires ? parsed : null;
  } catch {
    return null;
  }
}

/** Extract valid `{ x, y }` node positions from an untyped layout payload. */
export function parsePositions(value: unknown): Positions | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  const out: Positions = {};
  for (const [id, point] of Object.entries(value as Record<string, unknown>)) {
    if (!point || typeof point !== "object") continue;
    const { x, y } = point as { x?: unknown; y?: unknown };
    if (typeof x === "number" && Number.isFinite(x) && typeof y === "number" && Number.isFinite(y)) {
      out[id] = { x, y };
    }
  }
  return Object.keys(out).length ? out : undefined;
}

type GraphReplayLabelsSummary = {
  total_labels: number;
  caught: number;
  missed: number;
  false_firings: number;
  precision: number | null;
  recall: number | null;
  median_delay_seconds: number | null;
};

export type GraphReplaySummary = {
  ticks: number;
  passed: boolean;
  fired_count: number;
  fired_per_day: number | null;
  start?: string;
  end?: string;
  dataset_id?: string | null;
  failure_reason?: string;
  labels: GraphReplayLabelsSummary | null;
};

const isNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);

function medianOf(values: number[]): number | null {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid]! : (sorted[mid - 1]! + sorted[mid]!) / 2;
}

/** Safely decode a compact `replay` summary stored on a `GraphPart`. */
export function parseGraphReplaySummary(raw: unknown): GraphReplaySummary | null {
  if (!raw || typeof raw !== "object") return null;
  const record = raw as Record<string, unknown>;
  if (!isNumber(record.ticks) || typeof record.passed !== "boolean" || !isNumber(record.fired_count)) {
    return null;
  }
  let labels: GraphReplayLabelsSummary | null = null;
  if (record.label_evaluation && typeof record.label_evaluation === "object") {
    const evalRec = record.label_evaluation as Record<string, unknown>;
    if (isNumber(evalRec.total_labels) && isNumber(evalRec.caught) && isNumber(evalRec.missed)) {
      const delays = Array.isArray(evalRec.detection_delays_seconds)
        ? evalRec.detection_delays_seconds.filter(isNumber)
        : [];
      labels = {
        total_labels: evalRec.total_labels,
        caught: evalRec.caught,
        missed: evalRec.missed,
        false_firings: isNumber(evalRec.false_firings) ? evalRec.false_firings : 0,
        precision: isNumber(evalRec.precision) ? evalRec.precision : null,
        recall: isNumber(evalRec.recall) ? evalRec.recall : null,
        median_delay_seconds: medianOf(delays),
      };
    }
  }
  const failure = record.failure && typeof record.failure === "object"
    ? (record.failure as { reason?: unknown }).reason
    : undefined;
  return {
    ticks: record.ticks,
    passed: record.passed,
    fired_count: record.fired_count,
    fired_per_day: isNumber(record.fired_per_day) ? record.fired_per_day : null,
    start: typeof record.start === "string" ? record.start : undefined,
    end: typeof record.end === "string" ? record.end : undefined,
    dataset_id: typeof record.dataset_id === "string" ? record.dataset_id : null,
    failure_reason: typeof failure === "string" ? failure : undefined,
    labels,
  };
}

type GraphComponentStanding = {
  component: string;
  title: string;
  agent: boolean;
  builtIn: boolean;
  needsLiveReview: boolean;
  waitingReview: boolean;
  label: string;
  entry?: LibraryEntry;
};

type GraphReadiness = {
  components: GraphComponentStanding[];
  agentCount: number;
  needsLiveReviewCount: number;
  waitingReviewCount: number;
  summaryLine: string;
};

/** Summarize the unique components a graph uses and whether it is ready for shadow or live monitors. */
export function summarizeGraphReadiness(graph: Graph, library: Library): GraphReadiness {
  const seen = new Set<string>();
  const components: GraphComponentStanding[] = [];
  for (const node of graph.nodes) {
    if (seen.has(node.component)) continue;
    seen.add(node.component);
    const entry = library.get(node.component);
    if (!entry) {
      components.push({
        component: node.component,
        title: node.component,
        agent: false,
        builtIn: false,
        needsLiveReview: true,
        waitingReview: false,
        label: "Not in library",
      });
      continue;
    }
    const waiting = hasWaitingReview(entry.promotions);
    const liveApproved = entry.builtIn
      || entry.stage === "live"
      || Boolean(entry.reviewedFor?.includes("live"));
    components.push({
      component: entry.component,
      title: entry.card.title,
      agent: entry.author.kind === "agent",
      builtIn: entry.builtIn,
      needsLiveReview: !liveApproved,
      waitingReview: waiting,
      label: entry.builtIn ? "Built in" : entry.stage ? stageLabel(entry.stage, entry.reviewedFor, entry.promotions) : "Library",
      entry,
    });
  }
  const agentCount = components.filter(item => item.agent).length;
  const needsLiveReviewCount = components.filter(item => item.needsLiveReview).length;
  const waitingReviewCount = components.filter(item => item.waitingReview).length;

  let summaryLine: string;
  if (components.length === 0) {
    summaryLine = "No detection steps yet.";
  } else if (needsLiveReviewCount === 0) {
    summaryLine = "All steps are approved for shadow or live monitors.";
  } else if (waitingReviewCount > 0) {
    summaryLine = `Ready for shadow · ${waitingReviewCount} ${waitingReviewCount === 1 ? "component is" : "components are"} waiting for review before live.`;
  } else {
    summaryLine = `Ready for shadow · ${needsLiveReviewCount} ${needsLiveReviewCount === 1 ? "component needs" : "components need"} review before live.`;
  }

  return { components, agentCount, needsLiveReviewCount, waitingReviewCount, summaryLine };
}
