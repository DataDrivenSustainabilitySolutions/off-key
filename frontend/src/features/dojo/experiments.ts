import type { ExperimentFront, ExperimentSummary, Spread } from "@/types/dojo.generated";
import type { ChartThemeColors, TelemetryChartOption } from "../charts/telemetry-chart";

/** A cell's mean over its repeats, with their spread when there is more than one. */
export function formatSpread(value: Spread) {
  if (value.mean == null) return "–";
  const mean = Number(value.mean.toPrecision(3)).toString();
  return value.sd == null ? mean : `${mean} ± ${Number(value.sd.toPrecision(2))}`;
}

/** A difference with its sign, so higher and lower read at a glance. */
export function formatDelta(value: number | null | undefined) {
  if (value == null) return "–";
  const shown = Number(value.toPrecision(3));
  return `${shown > 0 ? "+" : ""}${shown}`;
}

/** A p-value in words that do not overstate it. */
export function describePValue(value: number | null | undefined) {
  if (value == null) return "Too few datasets differ to test";
  return value < 0.05 ? `p = ${value.toPrecision(2)}, unlikely to be chance` : `p = ${value.toPrecision(2)}, could be chance`;
}

/** How many of an experiment's runs are in each state, in words. */
export function experimentProgress(experiment: Pick<ExperimentSummary, "runs" | "complete">) {
  const count = (status: string) => experiment.runs[status] ?? 0;
  const waiting = count("queued") + count("running");
  const failed = count("failed") + count("cancelled");
  const parts = [];
  if (waiting) parts.push(`${waiting} ${waiting === 1 ? "run" : "runs"} waiting or running`);
  if (failed) parts.push(`${failed} failed or cancelled`);
  return parts.length ? parts.join(", ") : experiment.complete ? "Complete" : "Not started";
}

export type ObjectiveChoice = { metric: string; direction: "max" | "min" };
export type ConstraintChoice = { metric: string; bound: "<=" | ">="; value: string };

/** The query words for objectives and the constraints that have a number. */
export function frontQuery(objectives: ObjectiveChoice[], constraints: ConstraintChoice[]) {
  return {
    objectives: objectives.map(item => `${item.metric}:${item.direction}`),
    constraints: constraints.filter(item => item.value.trim() !== "" && Number.isFinite(Number(item.value)))
      .map(item => `${item.metric}${item.bound}${Number(item.value)}`),
  };
}

const axisName = (front: ExperimentFront, index: number) => {
  const objective = front.objectives[index]!;
  return `${objective.metric} (${objective.direction === "max" ? "higher" : "lower"} is better)`;
};

/**
 * Two objectives as a scatter: the front stands out with its arms named, arms behind it are muted, and arms
 * that break a constraint are hollow. The tooltip names the arm with its mean ± sd.
 */
export function frontChartOption(front: ExperimentFront, x: number, y: number, colors: ChartThemeColors): TelemetryChartOption {
  const across = front.points.flatMap(point => point.values[x]?.mean ?? []);
  const middle = (Math.min(...across) + Math.max(...across)) / 2;
  const group = (filter: (point: ExperimentFront["points"][number]) => boolean) => front.points.filter(filter)
    .flatMap(point => {
      const a = point.values[x]?.mean; const b = point.values[y]?.mean;
      return a == null || b == null ? [] : [{ value: [a, b], name: point.arm,
        sd: [point.values[x]?.sd ?? null, point.values[y]?.sd ?? null],
        label: { position: a > middle ? "left" as const : "right" as const } }];
    });
  const series = (name: string, data: ReturnType<typeof group>, style: Record<string, unknown>, size: number, named = false) =>
    ({ type: "scatter" as const, name, data, symbolSize: size, itemStyle: style, emphasis: { scale: 1.3 },
      label: { show: named, formatter: "{b}", color: colors.foreground, fontSize: 12 },
      labelLayout: { hideOverlap: true } });
  return {
    animation: false,
    aria: { enabled: true },
    grid: { left: 64, right: 24, top: 48, bottom: 48, containLabel: false },
    xAxis: { type: "value", name: axisName(front, x), nameLocation: "middle", nameGap: 32, scale: true,
      axisLabel: { color: colors.mutedForeground }, splitLine: { lineStyle: { color: colors.border } } },
    yAxis: { type: "value", name: axisName(front, y), nameLocation: "middle", nameGap: 48, scale: true,
      axisLabel: { color: colors.mutedForeground }, splitLine: { lineStyle: { color: colors.border } } },
    tooltip: { trigger: "item", formatter: (item: unknown) => {
      const { data } = item as { data: { name: string; value: [number, number]; sd: [number | null, number | null] } };
      const line = (index: 0 | 1) => formatSpread({ mean: data.value[index], sd: data.sd[index], repeats: 0 });
      return `${data.name}<br/>${line(0)} · ${line(1)}`;
    } },
    legend: { top: 0, textStyle: { color: colors.foreground } },
    series: [
      series("On the front", group(point => point.rank === 1), { color: colors.primary }, 14, true),
      series("Behind the front", group(point => point.rank != null && point.rank > 1), { color: colors.mutedForeground }, 10),
      series("Breaks a constraint", group(point => !point.feasible),
        { color: "transparent", borderColor: colors.mutedForeground, borderWidth: 1.5 }, 10),
    ],
  } as TelemetryChartOption;
}
