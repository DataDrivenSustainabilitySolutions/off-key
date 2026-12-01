import type { ExperimentSummary, Spread } from "@/types/dojo.generated";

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
