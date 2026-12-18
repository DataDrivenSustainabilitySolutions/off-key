import { useEffect, useMemo, useState } from "react";
import { Plus, X } from "lucide-react";
import { getErrorMessage } from "@/lib/errors";
import type { ExperimentFront } from "@/types/dojo.generated";
import { DOJO_LIMITS } from "@/types/dojo.generated";
import { EChart } from "../charts/EChart";
import { useChartColors } from "../charts/use-chart-colors";
import { dojoApi } from "./api";
import { type ConstraintChoice, type ObjectiveChoice, formatSpread, frontChartOption, frontQuery } from "./experiments";

const DEFAULT_OBJECTIVES: ObjectiveChoice[] = [
  { metric: "scores.vus_pr", direction: "max" },
  { metric: "false_alarms_per_day", direction: "min" },
];

/**
 * Several metrics at once: which arms no other arm beats on every objective, drawn as a scatter
 * of two of them, with constraints that rule arms out. `refresh` changes whenever new runs finish.
 */
export function ExperimentTradeOffs({ id, metrics, refresh }: { id: string; metrics: string[]; refresh: unknown }) {
  const { resolvedTheme, colors } = useChartColors();
  const [objectives, setObjectives] = useState(DEFAULT_OBJECTIVES);
  const [constraints, setConstraints] = useState<ConstraintChoice[]>([]);
  const [axes, setAxes] = useState<[number, number]>([0, 1]);
  const [front, setFront] = useState<ExperimentFront | null>(null);
  const [error, setError] = useState("");
  const query = frontQuery(objectives, constraints);
  const key = JSON.stringify(query);
  useEffect(() => {
    const controller = new AbortController();
    const { objectives: wanted, constraints: limits } = JSON.parse(key) as ReturnType<typeof frontQuery>;
    dojoApi.experimentFront(id, wanted, limits, controller.signal)
      .then(result => { if (!controller.signal.aborted) { setFront(result); setError(""); } })
      .catch(reason => { if (!controller.signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, [id, key, refresh]);
  const shown = front && JSON.stringify(front.objectives.map(item => `${item.metric}:${item.direction}`)) === JSON.stringify(query.objectives)
    ? front : null;
  const [x, y] = axes.map(axis => Math.min(axis, objectives.length - 1)) as [number, number];
  const option = useMemo(() => shown && frontChartOption(shown, x, y, colors), [shown, x, y, colors]);
  const setObjective = (index: number, change: Partial<ObjectiveChoice>) =>
    setObjectives(items => items.map((item, at) => at === index ? { ...item, ...change } : item));
  const removeObjective = (index: number) => {
    setObjectives(items => items.filter((_, at) => at !== index));
    setAxes(([a, b]) => [a > index ? a - 1 : a === index ? 0 : a, b > index ? b - 1 : b === index ? 1 : b]);
  };
  const setConstraint = (index: number, change: Partial<ConstraintChoice>) =>
    setConstraints(items => items.map((item, at) => at === index ? { ...item, ...change } : item));
  const name = (index: number) => objectives[index]?.metric ?? "";

  return <section className="dj-section" aria-label="Trade-offs">
    <div className="dj-section-head"><h2>Trade-offs</h2></div>
    <p className="dj-help">An arm is on the front when no other arm is at least as good on every objective and better on
      one. Each value is the mean over all datasets and repeats. Arms that break a constraint are left out of the front.</p>
    <fieldset className="dj-front-rows" aria-label="Objectives">
      <legend>Objectives</legend>
      {objectives.map((item, index) => <div key={index} className="dj-front-row">
        <select aria-label={`Objective ${index + 1}`} value={item.metric} onChange={event => setObjective(index, { metric: event.target.value })}>
          {metrics.map(metric => <option key={metric} value={metric}>{metric}</option>)}
        </select>
        <select aria-label={`Direction of objective ${index + 1}`} value={item.direction}
          onChange={event => setObjective(index, { direction: event.target.value as ObjectiveChoice["direction"] })}>
          <option value="max">higher is better</option><option value="min">lower is better</option>
        </select>
        {objectives.length > 2 && <button type="button" className="dj-action" aria-label={`Remove objective ${item.metric}`}
          onClick={() => removeObjective(index)}><X size={15} /></button>}
      </div>)}
      {objectives.length < DOJO_LIMITS.frontMetrics && <button type="button" className="dj-action"
        onClick={() => setObjectives(items => [...items, { metric: "cost.replay_seconds", direction: "min" }])}>
        <Plus size={15} /> Add objective</button>}
    </fieldset>
    <fieldset className="dj-front-rows" aria-label="Constraints">
      <legend>Constraints</legend>
      {constraints.map((item, index) => <div key={index} className="dj-front-row">
        <select aria-label={`Constraint ${index + 1}`} value={item.metric} onChange={event => setConstraint(index, { metric: event.target.value })}>
          {metrics.map(metric => <option key={metric} value={metric}>{metric}</option>)}
        </select>
        <select aria-label={`Bound of constraint ${index + 1}`} value={item.bound}
          onChange={event => setConstraint(index, { bound: event.target.value as ConstraintChoice["bound"] })}>
          <option value="<=">at most</option><option value=">=">at least</option>
        </select>
        <input aria-label={`Value of constraint ${index + 1}`} inputMode="decimal" value={item.value}
          onChange={event => setConstraint(index, { value: event.target.value })} />
        <button type="button" className="dj-action" aria-label={`Remove constraint ${item.metric}`}
          onClick={() => setConstraints(items => items.filter((_, at) => at !== index))}><X size={15} /></button>
      </div>)}
      {constraints.length < DOJO_LIMITS.frontMetrics && <button type="button" className="dj-action"
        onClick={() => setConstraints(items => [...items, { metric: "false_alarms_per_day", bound: "<=", value: "" }])}>
        <Plus size={15} /> Add constraint</button>}
    </fieldset>
    {error && <p className="ex-banner ex-error" role="alert">{error}</p>}
    {objectives.length > 2 && <div className="dj-field-row">
      {(["Across", "Up"] as const).map((label, axis) => <label key={label} className="dj-field">{label}
        <select value={axes[axis]} onChange={event => setAxes(current =>
          (axis === 0 ? [Number(event.target.value), current[1]] : [current[0], Number(event.target.value)]))}>
          {objectives.map((item, index) => <option key={index} value={index}>{item.metric}</option>)}
        </select></label>)}
    </div>}
    {shown && option && <>
      {!shown.complete && <p className="dj-help" role="status">Some runs are still going, so the front can still change.</p>}
      <EChart option={option} resolvedTheme={resolvedTheme} className="dj-chart dj-chart--front"
        accessibleDescription={`${shown.points.length} arms by ${name(x)} and ${name(y)}; ${shown.front.length} on the front`} />
      <div className="dj-table-scroll"><table className="dj-table dj-front-table" aria-label="Arms by front">
        <thead><tr><th scope="col">Arm</th><th scope="col" className="dj-num">Rank</th>
          {shown.objectives.map(item => <th key={item.metric} scope="col" className="dj-num">{item.metric}</th>)}
          <th scope="col">Why not on the front</th></tr></thead>
        <tbody>{[...shown.points].sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity)).map(point =>
          <tr key={point.arm} className={point.rank === 1 ? "dj-row-chosen" : undefined}>
            <th scope="row" className="dj-name">{point.arm}</th>
            <td className="dj-num">{point.rank ?? "–"}</td>
            {point.values.map((value, index) => <td key={index} className="dj-num">{formatSpread(value)}</td>)}
            <td>{point.violations.length ? `Breaks ${point.violations.join(", ")}`
              : point.dominated_by.length ? `Beaten by ${point.dominated_by.join(", ")}` : ""}</td>
          </tr>)}</tbody>
      </table></div>
    </>}
  </section>;
}
