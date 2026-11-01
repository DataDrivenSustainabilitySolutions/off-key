import { LOCALE } from "@/lib/locale";
import type { EndedMonitorData } from "@/types/pipelines.generated";

const count = (value: number, one: string, many: string) => `${value.toLocaleString(LOCALE)} ${value === 1 ? one : many}`;

/** What erasing an ended monitor removes, in words. */
export function describeErase({ alarms, results, runs }: EndedMonitorData) {
  const replaced = runs > 1 ? ` from this monitor and the ${count(runs - 1, "run", "runs")} it replaced` : "";
  return `This erases ${count(results, "saved result", "saved results")} and ${count(alarms, "anomaly", "anomalies")}${replaced}, `
    + "and removes it from Ended. This cannot be undone.";
}
