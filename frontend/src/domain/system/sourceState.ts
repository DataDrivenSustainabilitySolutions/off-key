import type { ActiveService } from "@/types/monitoring";
import type { LiveStatus } from "@/types/system-live";
import type { SystemRuntime } from "@/types/system";
import type { SourceState } from "@/types/source-state";
import type { ExplorerNode } from "./navigationIndex";
import { readingActivity, type ReadingActivitySource } from "./readingActivity";

/** The running monitors of each catalogue reading. */
export type ReadingWatchers = ReadonlyMap<string, readonly ActiveService[]>;

export function readingWatchers(services: readonly ActiveService[]): ReadingWatchers {
  const watchers = new Map<string, ActiveService[]>();
  for (const service of services) {
    if (!service.active) continue;
    for (const id of service.reading_ids) {
      const list = watchers.get(id);
      if (list) list.push(service);
      else watchers.set(id, [service]);
    }
  }
  return watchers;
}

/** Anomalies of the last 24 hours from the monitors that watch any of these readings, each monitor once. */
export function anomalyCount(streamIds: readonly string[], watchers: ReadingWatchers): number {
  const seen = new Set<string>();
  let count = 0;
  for (const id of streamIds) {
    for (const service of watchers.get(id) ?? []) {
      if (seen.has(service.id)) continue;
      seen.add(service.id);
      count += service.alarms_24h ?? 0;
    }
  }
  return count;
}

const anomaliesText = (count: number) => count === 1 ? "1 anomaly" : `${count} anomalies`;
const watchedText = (count: number) => `Watched by ${count === 1 ? "1 monitor" : `${count} monitors`}`;

export function readingState(node: Pick<ExplorerNode, "streamIds" | "connectionId">, source: ReadingActivitySource | undefined,
  status: LiveStatus | undefined, now: number, watchers: ReadingWatchers | undefined): SourceState {
  const activity = readingActivity(node, source, status, now);
  const monitors = new Set(node.streamIds.flatMap(id => watchers?.get(id) ?? []).map(service => service.id)).size;
  const watched = monitors ? ` ${watchedText(monitors)}.` : "";
  const anomalies = anomalyCount(node.streamIds, watchers ?? new Map());
  if (anomalies > 0) {
    return { tone: "anomaly", filled: activity.receiving, summary: anomaliesText(anomalies), monitors,
      label: `${anomaliesText(anomalies)} in the last 24 hours. ${activity.label}${watched}` };
  }
  if (monitors && !activity.receiving) {
    return { tone: "problem", filled: false, summary: "No fresh data", monitors,
      label: `No fresh data arrives. ${activity.label}${watched}` };
  }
  if (activity.listening) {
    return { tone: "live", filled: activity.receiving, summary: activity.receiving ? "Receiving" : "Waiting", monitors,
      label: `${activity.label}${watched}` };
  }
  return { tone: "off", filled: false, summary: "Not recorded", label: activity.label };
}

const BROKER_PROBLEMS: Record<string, { summary: string; label: string }> = {
  reconnecting: { summary: "Reconnecting", label: "The broker connection is reconnecting." },
  error: { summary: "Unreachable", label: "The broker cannot be reached." },
  blocked: { summary: "Unreachable", label: "The broker cannot be reached." },
};

/** A broker shows a circle only while its recording connection fails. */
export function brokerProblem(runtime: SystemRuntime | undefined, connectionId: string | undefined): SourceState | undefined {
  const source = runtime?.ingress?.sources?.[connectionId ?? ""];
  const problem = source && BROKER_PROBLEMS[source.state];
  return problem ? { tone: "problem", filled: false, summary: problem.summary,
    label: source.message ? `${problem.label} ${source.message}` : problem.label } : undefined;
}

/**
 * What a broker's recording connection is doing, in the words every page uses:
 * Recording, Reconnecting, Unreachable, Starting or Not recorded.
 */
export function brokerRecording(
  source: { state: string } | undefined,
  enabledReadings: number,
  protocol?: "mqtt" | "http" | "push",
): string {
  if (protocol === "push") return enabledReadings > 0 ? "Recording" : "Not recorded";
  if (source?.state === "connected") return "Recording";
  const problem = source && BROKER_PROBLEMS[source.state];
  if (problem) return problem.summary;
  return source || enabledReadings > 0 ? "Starting" : "Not recorded";
}
