import { useEffect, useMemo, useState } from "react";
import { epochMilliseconds } from "@/lib/timestamps";
import { getErrorMessage } from "@/lib/errors";
import { getLocalTimeZone } from "@/lib/locale";
import type { InvestigationEntry, LabelView, RunView } from "@/types/dojo.generated";
import { ChartKey } from "../charts/ChartKey";
import { EChart } from "../charts/EChart";
import { useChartColors } from "../charts/use-chart-colors";
import { dojoApi } from "./api";
import { datasetChartOption } from "./dojo-chart";
import { useRunAlarms } from "./hooks";
import type { ChartPoint } from "./model";

const timeZone = getLocalTimeZone();
const SERIES = 2;
const PAGES = 5;
const PAGE = 2000;

type Loaded = { run: RunView; labels: LabelView[]; points: Record<string, ChartPoint[]> };

/** The values a case's run read around its window, between `from` and `to`, at most a few pages a series. */
async function windowPoints(datasetId: string, seriesId: string, from: number, to: number, signal: AbortSignal) {
  const points: ChartPoint[] = [];
  let after: string | undefined = new Date(from).toISOString();
  for (let page = 0; page < PAGES && after; page += 1) {
    const read = await dojoApi.points(datasetId, seriesId, { after, limit: PAGE }, signal);
    for (const item of read.items) {
      const time = epochMilliseconds(item.timestamp);
      if (time > to) return points;
      points.push([time, item.value]);
    }
    after = read.next_after ?? undefined;
  }
  return points;
}

/**
 * A case as a reviewer sees it: the run's values around the window it names, the dataset's labels, the run's alarms
 * below, and the window itself as a dashed band.
 */
export function InvestigationCase({ entry }: { entry: InvestigationEntry }) {
  const { resolvedTheme, colors } = useChartColors();
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState("");
  const start = epochMilliseconds(entry.start_at!);
  const end = epochMilliseconds(entry.end_at!);
  const pad = Math.max((end - start) / 2, 60_000);
  const from = start - pad;
  const to = end + pad;
  const runId = entry.run_id!;
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void (async () => {
      const run = await dojoApi.run(runId, signal);
      const [labels, ...series] = await Promise.all([dojoApi.labels(run.dataset_id, signal),
        ...run.bindings.slice(0, SERIES).map(item => windowPoints(run.dataset_id, item.series_id, from, to, signal))]);
      return { run, labels: labels.items, points: Object.fromEntries(run.bindings.slice(0, SERIES).map((item, index) => [item.series_id, series[index]!])) };
    })().then(result => { if (!signal.aborted) { setLoaded(result); setError(""); } },
      reason => { if (!signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, [runId, from, to]);
  const alarms = useRunAlarms(loaded ? [runId] : []);
  const option = useMemo(() => loaded && datasetChartOption({
    series: loaded.run.bindings.slice(0, SERIES).map(item => ({ id: item.series_id, name: item.series_name, unit: null,
      points: loaded.points[item.series_id] ?? [] })),
    labels: loaded.labels.map(label => ({ id: label.id, start: epochMilliseconds(label.start_at), end: epochMilliseconds(label.end_at), note: label.note }))
      .filter(label => label.end >= from && label.start <= to),
    alarms: [{ id: runId, name: loaded.run.name || "Alarms", times: (alarms.loaded[runId]?.times ?? []).filter(time => time >= from && time <= to) }],
    draft: { start, end },
    colors, timeZone,
  }), [loaded, alarms.loaded, runId, from, to, start, end, colors]);
  if (entry.missing) return <p className="dj-help">The run this case names was deleted after it was written.</p>;
  if (error || alarms.error) return <p className="dj-error" role="alert">{error || alarms.error}</p>;
  if (!option) return <p className="dj-loading" role="status">Loading the case…</p>;
  return <div className="dj-case">
    <EChart option={option} resolvedTheme={resolvedTheme} className="dj-chart dj-chart--case"
      accessibleDescription={`Values of the run around the case window, with labels and alarms`} />
    <ChartKey entries={[{ kind: "label", label: "Case window", color: colors.mutedForeground },
      ...loaded!.labels.length ? [{ kind: "label" as const, label: "Label", color: colors.foreground }] : [],
      { kind: "alarm-bar", label: "Alarm", color: colors.alarmBoundary }]} />
  </div>;
}
