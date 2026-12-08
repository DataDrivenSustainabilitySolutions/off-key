import type { TelemetryDataPoint } from "@/types/telemetry";
import { epochMicroseconds } from "@/lib/timestamps";

/** A catalogue reading that records, so it has history to poll. */
export type ReadingMonitoringBinding = { readingId: string };

/**
 * Recorded values by time, the newest `limit` of them. Values that only extend the
 * history are appended without re-sorting it, and no new values keep the same array,
 * so a chart fed from it does not redraw.
 */
export function mergeReadingHistory(
  current: TelemetryDataPoint[],
  incoming: readonly TelemetryDataPoint[],
  limit = 4096,
): TelemetryDataPoint[] {
  const valid: Array<[bigint, TelemetryDataPoint]> = [];
  for (const point of incoming) {
    const time = epochMicroseconds(point.timestamp);
    if (time !== undefined && Number.isFinite(point.value)) valid.push([time, point]);
  }
  if (!valid.length) return current.length > limit ? current.slice(-limit) : current;
  const last = current.length ? epochMicroseconds(current[current.length - 1]!.timestamp) : undefined;
  const appends = valid.every(([time], index) => index ? time > valid[index - 1]![0] : last === undefined || time > last);
  if (appends) return [...current, ...valid.map(([, point]) => point)].slice(-limit);
  const points = new Map<bigint, TelemetryDataPoint>();
  for (const point of current) {
    const time = epochMicroseconds(point.timestamp);
    if (time !== undefined && Number.isFinite(point.value)) points.set(time, point);
  }
  for (const [time, point] of valid) points.set(time, point);
  return [...points.entries()].sort(([left], [right]) => left === right ? 0 : left < right ? -1 : 1)
    .slice(-limit).map(([, point]) => point);
}
