import type { MonitorSummary } from "@/types/pipelines.generated";

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/**
 * What an agent is running, in one line. An agent is known by its name, which
 * no two keys share.
 */
export function agentActivity(name: string, monitors: readonly MonitorSummary[]): string {
  const own = (author: string | undefined, kind: string | undefined) => kind === "agent" && author?.toLowerCase() === name.toLowerCase();
  const running = monitors.filter(monitor => monitor.active && own(monitor.origin?.author, monitor.origin?.author_kind));
  if (!running.length) return "No monitors yet";
  const shadow = running.filter(monitor => monitor.shadow).length;
  return `${count(running.length, "monitor")} running${shadow ? ` (${shadow} in shadow)` : ""}`;
}
