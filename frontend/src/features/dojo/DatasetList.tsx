import { useCallback, useState, type ReactNode } from "react";
import { useAuth } from "@/auth/AuthContext";
import { X } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/hooks/use-confirm";
import { usePollingLoop } from "@/hooks/use-polling";
import { getErrorMessage } from "@/lib/errors";
import type { DatasetSummary, DatasetView, ExperimentSummary, InvestigationSummary, SuiteSummary } from "@/types/dojo.generated";
import type { SystemStream } from "@/types/system";
import { dojoApi } from "./api";
import { experimentProgress } from "./experiments";
import { STATUS } from "./investigations";
import { BenchmarkImportDialog, CsvImportDialog, HistoryImportDialog } from "./DatasetImport";
import { useBulkDelete, useSelection } from "./listing";
import { ListTable, type ListColumn } from "./ListTable";
import { formatInstant, formatShortDate, formatShortSpan, formatSpan } from "./model";
import { SuiteCreateDialog } from "./SuiteDialogs";
import { InvestigationDialog } from "./InvestigationDialog";
import { LOCALE } from "@/lib/locale";

const ORIGIN = { csv: "CSV upload", history: "Recorded readings", benchmark: "Public benchmark" } as const;

/**
 * The Dojo's front page shows your own datasets, the benchmarks (suites and the public series they use), the experiments
 * run over them or the investigations that cite them.
 */
export type DojoView = "datasets" | "benchmarks" | "experiments" | "investigations";
const MODES: { id: DojoView; label: string }[] = [{ id: "datasets", label: "Datasets" }, { id: "benchmarks", label: "Benchmarks" },
  { id: "experiments", label: "Experiments" }, { id: "investigations", label: "Investigations" }];

const plural = (count: number, one: string, many: string) => count === 1 ? one : many;
const created = <Row extends { created_at: string }>(): ListColumn<Row> => ({
  id: "created", label: "Created", wide: true, sort: row => row.created_at,
  cell: row => <time dateTime={row.created_at} title={formatInstant(row.created_at)}>{formatShortDate(row.created_at)}</time>,
});
const values: ListColumn<DatasetSummary> = { id: "values", label: "Values", numeric: true, sort: row => row.point_count,
  cell: row => row.point_count.toLocaleString(LOCALE), unit: () => "values" };
const DATASET_COLUMNS: ListColumn<DatasetSummary>[] = [values,
  { id: "span", label: "Time span", sort: row => row.start_at ?? "",
    cell: row => <span title={formatSpan(row.start_at, row.end_at)}>{formatShortSpan(row.start_at, row.end_at)}</span> },
  created()];
// Public series run on made-up timestamps, so their span says nothing.
const SERIES_COLUMNS: ListColumn<DatasetSummary>[] = [values, created()];
const SUITE_COLUMNS: ListColumn<SuiteSummary>[] = [
  { id: "datasets", label: "Datasets", numeric: true, sort: row => row.datasets, cell: row => row.datasets,
    unit: row => plural(row.datasets, "dataset", "datasets") },
  { id: "studies", label: "Studies", numeric: true, sort: row => row.studies, cell: row => row.studies,
    unit: row => plural(row.studies, "study", "studies") },
  created()];
const EXPERIMENT_COLUMNS: ListColumn<ExperimentSummary>[] = [
  { id: "arms", label: "Arms", numeric: true, sort: row => row.arms, cell: row => row.arms, unit: row => plural(row.arms, "arm", "arms") },
  { id: "suites", label: "Suites", numeric: true, sort: row => row.suites, cell: row => row.suites,
    unit: row => plural(row.suites, "suite", "suites") },
  created()];
const INVESTIGATION_COLUMNS: ListColumn<InvestigationSummary>[] = [
  { id: "status", label: "Status", sort: row => row.status, cell: row => <span className={`dj-status dj-status--${row.status}`}>{STATUS[row.status].label}</span> },
  { id: "entries", label: "Entries", numeric: true, sort: row => Object.values(row.entries).reduce((a, b) => a + b, 0),
    cell: row => Object.values(row.entries).reduce((a, b) => a + b, 0), unit: () => "entries" },
  { id: "updated", label: "Last entry", wide: true, sort: row => row.updated_at,
    cell: row => <time dateTime={row.updated_at} title={formatInstant(row.updated_at)}>{formatShortDate(row.updated_at)}</time> },
];
const NEWEST = { column: "created", descending: true };

export function DatasetList({ view, viewHref, datasetHref, suiteHref, experimentHref, investigationHref, onCreated, scope, readings, selection: catalogueSelection }: {
  view: DojoView;
  viewHref: (view: DojoView) => string;
  datasetHref: (id: string) => string;
  suiteHref: (id: string) => string;
  experimentHref: (id: string) => string;
  investigationHref: (id: string) => string;
  onCreated: (dataset: DatasetView) => void;
  scope?: string;
  readings: SystemStream[];
  /** The catalogue selection, with a link to its readings. */
  selection?: ReactNode;
}) {
  const { can } = useAuth();
  const editable = can("use_dojo");
  const [loaded, setDatasets] = useState<DatasetSummary[] | null>(null);
  const [error, setError] = useState("");
  const [allSuites, setSuites] = useState<SuiteSummary[]>([]);
  const [experiments, setExperiments] = useState<ExperimentSummary[]>([]);
  const [investigations, setInvestigations] = useState<InvestigationSummary[]>([]);
  const [opening, setOpening] = useState(false);
  const [importing, setImporting] = useState<"csv" | "history" | "benchmark" | "suite" | null>(null);
  const [confirm, confirmation] = useConfirm();
  const navigate = useNavigate();
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const [page, suitePage, experimentPage, investigationPage] = await Promise.all([dojoApi.datasets({ limit: 100 }, signal),
        dojoApi.suites({ limit: 100 }, signal), dojoApi.experiments({ limit: 100 }, signal), dojoApi.investigations({ limit: 100 }, signal)]);
      if (!signal.aborted) {
        setDatasets(page.items); setSuites(suitePage.items); setExperiments(experimentPage.items); setInvestigations(investigationPage.items);
        setError("");
      }
    } catch (reason) {
      if (!signal.aborted) setError(getErrorMessage(reason));
    }
  }, []);
  const { reload } = usePollingLoop(load, { startImmediately: true });
  const removal = useBulkDelete(reload);
  const suites = removal.kept(allSuites);
  const datasets = loaded && removal.kept(loaded);
  const own = datasets?.filter(item => item.origin !== "benchmark") ?? null;
  const series = datasets?.filter(item => item.origin === "benchmark") ?? [];
  // One selection per view: suites and series share the benchmarks view's bar.
  const shown = view === "experiments" || view === "investigations" ? [] : view === "datasets" ? (own ?? []).map(item => item.id) : [...suites.map(item => item.id), ...series.map(item => item.id)];
  const selection = useSelection(shown);
  const pick = editable ? selection : undefined;
  const chosenSuites = suites.filter(item => selection.chosen.has(item.id));
  const chosenDatasets = (datasets ?? []).filter(item => selection.chosen.has(item.id) && shown.includes(item.id));

  const removeChosen = async () => {
    const parts = [chosenSuites.length && `${chosenSuites.length} ${plural(chosenSuites.length, "suite", "suites")}`,
      chosenDatasets.length && `${chosenDatasets.length} ${plural(chosenDatasets.length, "dataset", "datasets")}`].filter(Boolean);
    if (!await confirm({ title: `Delete ${parts.join(" and ")}?`,
      description: chosenDatasets.length
        ? "Datasets take their values, labels, runs and results with them; suites take their studies. This cannot be undone."
        : "Their studies and runs go with them; their datasets stay. This cannot be undone.",
      confirmLabel: "Delete", destructive: true })) return;
    selection.clear();
    await removal.remove([...chosenSuites, ...chosenDatasets],
      () => dojoApi.deleteItems({ suite_ids: chosenSuites.map(item => item.id), dataset_ids: chosenDatasets.map(item => item.id) }));
  };

  const chosen = chosenSuites.length + chosenDatasets.length;
  return <section className="dj-page" aria-label="Dojo datasets">
    <header className="dj-header">
      <div><h1>Dojo</h1>
        <p className="app-page-subtitle">Try detection designs on data you already have, before they monitor anything.</p>
        {view === "datasets" && catalogueSelection}</div>
      {editable && view === "investigations" && <div className="dj-actions">
        <button type="button" className="dj-primary" onClick={() => setOpening(true)}>Ask a question</button></div>}
      {editable && view !== "experiments" && view !== "investigations" && (view === "datasets" ? <div className="dj-actions">
        <button type="button" className="dj-action" onClick={() => setImporting("csv")}>Upload CSV</button>
        <button type="button" className="dj-action" onClick={() => setImporting("history")}>Copy recorded readings</button>
      </div> : <div className="dj-actions">
        <button type="button" className="dj-action" onClick={() => setImporting("benchmark")}>Add public series</button>
        <button type="button" className="dj-primary" disabled={!datasets?.length} onClick={() => setImporting("suite")}>New suite</button>
      </div>)}
    </header>
    <nav className="dj-mode" aria-label="Dojo view">
      {MODES.map(item => <Link key={item.id} to={viewHref(item.id)} aria-current={view === item.id ? "page" : undefined}>
        {item.label}<span>{item.id === "datasets" ? own?.length ?? "" : item.id === "benchmarks" ? suites.length
          : item.id === "experiments" ? experiments.length : investigations.length}</span></Link>)}
    </nav>
    {error && <p className="ex-banner ex-error" role="alert">{error}<button onClick={() => void reload()}>Retry</button></p>}
    {removal.error && <p className="dj-error" role="alert">{removal.error}</p>}
    {chosen > 0 && <div className="dj-selection" role="region" aria-label="Selection">
      <strong>{chosen} selected</strong>
      <Button variant="ghost" size="sm" className="dj-clear-selection" aria-label="Clear selection" onClick={selection.clear}><X size={14} /></Button>
      <Button variant="default" size="sm" className="dj-delete-selected" onClick={() => void removeChosen()}>
        Delete selected</Button>
    </div>}
    {datasets === null && !error ? <p className="dj-loading" role="status">Loading…</p>
      : view === "investigations" ? investigations.length === 0 ? <div className="dj-empty"><h2>No investigations yet</h2>
        <p>An investigation is a question answered with evidence: the plan written first, the experiments and runs it rests on,
          the moments in a run someone looked at and judged, and a conclusion a member reviews. Agents keep them with the
          investigate tool; ask a question here to start one.</p></div>
        : <ListTable label="Investigations" rows={investigations} rowId={item => item.id} name={item => item.question}
          href={item => investigationHref(item.id)}
          note={item => item.created_by_agent && <small>by agent {item.created_by_agent}</small>}
          columns={INVESTIGATION_COLUMNS} initial={{ column: "updated", descending: true }} />
      : view === "experiments" ? experiments.length === 0 ? <div className="dj-empty"><h2>No experiments yet</h2>
        <p>An experiment runs several designs over several suites, with their settings varied and repeated over seeds, and shows
          the results as one table. Agents start them with the run_experiment tool; anyone else through the API.</p></div>
        : <ListTable label="Experiments" rows={experiments} rowId={item => item.id} name={item => item.name} href={item => experimentHref(item.id)}
          note={item => <small>{[experimentProgress(item), item.created_by_agent && `by agent ${item.created_by_agent}`].filter(Boolean).join(" · ")}</small>}
          columns={EXPERIMENT_COLUMNS} initial={NEWEST} />
      : view === "datasets" ? own?.length === 0 ? <div className="dj-empty"><h2>No datasets yet</h2>
        <p>{editable ? "Upload a CSV file, or pick a device or reading in the catalogue and copy what it recorded." : "Datasets appear here when a member adds them."}</p></div>
        : own && <ListTable label="Datasets" rows={own} rowId={item => item.id} name={item => item.name} href={item => datasetHref(item.id)}
          note={item => <small>{ORIGIN[item.origin]}{item.series_count > 1 ? ` · ${item.series_count} series` : ""}</small>}
          columns={DATASET_COLUMNS} initial={NEWEST} selection={pick} />
      : <>
        {suites.length === 0 ? <div className="dj-empty"><h2>No benchmark suites yet</h2>
          <p>A suite is a fixed set of labelled datasets. Every design run over it is scored the same way, so designs can be ranked.</p></div>
          : <ListTable label="Benchmark suites" rows={suites} rowId={item => item.id} name={item => item.name} href={item => suiteHref(item.id)}
            note={item => item.created_by_agent && <small>By agent {item.created_by_agent}{item.reviewed ? "" : ", not yet reviewed"}</small>}
            columns={SUITE_COLUMNS} initial={NEWEST} selection={pick} />}
        {series.length > 0 && <>
          <h2 className="dj-section-title">Public series</h2>
          <ListTable label="Public series" rows={series} rowId={item => item.id} name={item => item.name} href={item => datasetHref(item.id)}
            columns={SERIES_COLUMNS} initial={{ column: "name", descending: false }} selection={pick} />
        </>}
      </>}
    <SuiteCreateDialog open={importing === "suite"} datasets={datasets ?? []} onOpenChange={open => setImporting(open ? "suite" : null)}
      onCreated={suite => navigate(suiteHref(suite.id))} />
    <CsvImportDialog open={importing === "csv"} onOpenChange={open => setImporting(open ? "csv" : null)} onCreated={onCreated} />
    <BenchmarkImportDialog open={importing === "benchmark"} onOpenChange={open => setImporting(open ? "benchmark" : null)}
      onImported={result => {
        // One series opens its dataset; several stay in the list.
        const [only] = result.items;
        if (result.items.length === 1 && only) void dojoApi.dataset(only.id).then(onCreated, () => void reload());
        else void reload();
      }} />
    <HistoryImportDialog open={importing === "history"} onOpenChange={open => setImporting(open ? "history" : null)}
      onCreated={onCreated} scope={scope} readings={readings} />
    <InvestigationDialog open={opening} onOpenChange={setOpening} onCreated={made => navigate(investigationHref(made.id))} />
    {confirmation}
  </section>;
}
