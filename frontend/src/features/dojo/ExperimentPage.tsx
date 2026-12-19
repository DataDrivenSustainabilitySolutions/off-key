import { useCallback, useState } from "react";
import { Download, Trash2 } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { Breadcrumb } from "@/components/Breadcrumb";
import { useConfirm } from "@/hooks/use-confirm";
import { useDetailDocumentTitle } from "@/hooks/use-document-title";
import { usePollingLoop } from "@/hooks/use-polling";
import { getErrorMessage } from "@/lib/errors";
import type { ExperimentTable, ExperimentView } from "@/types/dojo.generated";
import { dojoApi } from "./api";
import { describePValue, experimentProgress, formatDelta, formatSpread } from "./experiments";
import { formatShortDate } from "./model";
import { ExperimentTradeOffs } from "./ExperimentTradeOffs";

const POLL_MS = 5000;

/**
 * One experiment as a table: arms as rows, datasets as columns, any metric of a run in each cell,
 * and every arm against a baseline. Members read, export, cancel and delete it here; agents and
 * the API start one.
 */
export function ExperimentPage({ id, listHref, onDeleted }: { id: string; listHref: string; onDeleted: () => void }) {
  const { can } = useAuth();
  const editable = can("use_dojo");
  const navigate = useNavigate();
  const [experiment, setExperiment] = useState<ExperimentView | null>(null);
  const [table, setTable] = useState<ExperimentTable | null>(null);
  const [metric, setMetric] = useState("scores.vus_pr");
  const [baseline, setBaseline] = useState<string>();
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [confirm, confirmation] = useConfirm();
  useDetailDocumentTitle(experiment?.name ?? "Experiment", "Designs");
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const [view, next] = await Promise.all([dojoApi.experiment(id, signal),
        dojoApi.experimentTable(id, { metric, baseline }, signal)]);
      if (!signal.aborted) { setExperiment(view); setTable(next); setError(""); }
    } catch (reason) {
      if (!signal.aborted) setError(getErrorMessage(reason));
    }
  }, [id, metric, baseline]);
  const pending = !table || !table.complete;
  const { reload } = usePollingLoop(load, { startImmediately: true, intervalMs: pending ? POLL_MS : undefined,
    schedule: "after-completion", pauseWhenHidden: true, resumeOnVisible: true });
  const back = [{ label: "Designs", onClick: () => navigate("/designs") }, { label: "Experiments", onClick: () => navigate(listHref) }];
  const act = async (action: () => Promise<unknown>) => {
    setActionError("");
    try { await action(); await reload(); } catch (reason) { setActionError(getErrorMessage(reason)); }
  };
  const remove = async () => {
    if (!experiment || !await confirm({ title: `Delete ${experiment.name}?`,
      description: "Its runs and results go with it; its datasets stay. This cannot be undone.",
      confirmLabel: "Delete experiment", destructive: true })) return;
    try { await dojoApi.deleteExperiment(id); onDeleted(); }
    catch (reason) { setActionError(getErrorMessage(reason)); }
  };
  const exportCsv = () => act(async () => {
    const url = URL.createObjectURL(await dojoApi.experimentCsv(id));
    const link = document.createElement("a");
    link.href = url;
    link.download = `experiment-${id}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  });

  if (!experiment || !table) return <section className="dj-page">
    <Breadcrumb steps={back} current="Experiment" />
    {error ? <p className="ex-banner ex-error" role="alert">{error}<button onClick={() => void reload()}>Retry</button></p>
      : <p className="dj-loading" role="status">Loading experiment…</p>}
  </section>;
  const running = (experiment.runs.queued ?? 0) + (experiment.runs.running ?? 0) > 0;
  const totalRuns = experiment.cells.length;
  const meta = [`${experiment.arms} ${experiment.arms === 1 ? "arm" : "arms"}`,
    `${experiment.datasets} ${experiment.datasets === 1 ? "dataset" : "datasets"}`,
    `${totalRuns} ${totalRuns === 1 ? "run" : "runs"}`,
    experiment.created_by_agent ? `made by agent ${experiment.created_by_agent}` : "made by a member",
    `created ${formatShortDate(experiment.created_at)}`];
  const repeats = experiment.repeat_over.length ? `Repeats over ${experiment.repeat_over.join(", ")}: each cell shows the mean ± standard deviation.` : "";
  const cell = (arm: string, datasetId: string, cells: ExperimentTable["cells"]) => {
    const found = cells.find(item => item.arm === arm && item.dataset_id === datasetId);
    if (!found) return "–";
    return <>{formatSpread(found.value)}{found.pending > 0 && <small>{found.pending} pending</small>}</>;
  };
  return <section className="dj-page dj-detail" aria-label={`Experiment ${experiment.name}`}>
    <Breadcrumb steps={back} current={experiment.name} />
    <div className="dj-detail-header">
      <div><h1>{experiment.name}</h1>
        <p className="dj-meta">{experiment.description && <>{experiment.description}<br /></>}{meta.join(" · ")}<br />
          {experimentProgress(experiment)}</p></div>
      <div className="dj-detail-actions">
        <button type="button" className="dj-action" onClick={() => void exportCsv()}><Download size={15} /> Export CSV</button>
        {editable && running && <button type="button" className="dj-action"
          onClick={() => void act(() => dojoApi.cancelExperiment(id))}>Cancel runs</button>}
        {editable && <button type="button" className="dj-action" aria-label="Delete experiment" title="Delete experiment"
          onClick={() => void remove()}><Trash2 size={15} /></button>}
      </div>
    </div>
    {actionError && <p className="dj-error" role="alert">{actionError}</p>}
    {error && <p className="ex-banner ex-error" role="alert">{error}</p>}
    <div className="dj-field-row">
      <label className="dj-field">Metric<select value={metric} onChange={event => setMetric(event.target.value)}>
        {table.metrics.map(item => <option key={item} value={item}>{item}</option>)}
      </select></label>
      <label className="dj-field">Baseline<select value={table.baseline} onChange={event => setBaseline(event.target.value)}>
        {table.arms.map(item => <option key={item} value={item}>{item}</option>)}
      </select></label>
    </div>
    {repeats && <p className="dj-help">{repeats}</p>}
    <div className="dj-table-scroll"><table className="dj-table" aria-label="Experiment results">
      <thead><tr><th scope="col">Arm</th>
        {table.datasets.map(item => <th key={item.id} scope="col" className="dj-num">{item.name}</th>)}
        <th scope="col" className="dj-num">All datasets</th></tr></thead>
      <tbody>{table.arms.map(arm => <tr key={arm} className={arm === table.baseline ? "dj-row-chosen" : undefined}>
        <th scope="row" className="dj-name">{arm}{arm === table.baseline && <small>baseline</small>}</th>
        {table.datasets.map(item => <td key={item.id} className="dj-num">{cell(arm, item.id, table.cells)}</td>)}
        <td className="dj-num">{cell(arm, "", table.overall)}</td>
      </tr>)}</tbody>
    </table></div>
    {table.comparisons.length > 0 && <section className="dj-section" aria-label="Against the baseline">
      <div className="dj-section-head"><h2>Against the baseline</h2></div>
      <p className="dj-help">Each arm paired with {table.baseline} on the same dataset and repeat, by {table.metric}.</p>
      <div className="dj-table-scroll"><table className="dj-table" aria-label="Arms against the baseline">
        <thead><tr><th scope="col">Arm</th><th scope="col" className="dj-num">Higher</th><th scope="col" className="dj-num">Lower</th>
          <th scope="col" className="dj-num">Level</th><th scope="col" className="dj-num">Mean difference</th><th scope="col">Test</th></tr></thead>
        <tbody>{table.comparisons.map(item => <tr key={item.arm}>
          <th scope="row" className="dj-name">{item.arm}</th>
          <td className="dj-num">{item.higher}</td><td className="dj-num">{item.lower}</td><td className="dj-num">{item.ties}</td>
          <td className="dj-num">{formatDelta(item.mean_delta)}</td>
          <td>{describePValue(item.p_value)}</td>
        </tr>)}</tbody>
      </table></div>
    </section>}
    <ExperimentTradeOffs id={id} metrics={table.metrics} refresh={table} />
    {confirmation}
  </section>;
}
