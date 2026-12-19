import { useCallback, useState, type ReactNode } from "react";
import { useAuth } from "@/auth/AuthContext";
import { X } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/hooks/use-confirm";
import { usePollingLoop } from "@/hooks/use-polling";
import { getErrorMessage } from "@/lib/errors";
import type { DatasetSummary, DatasetView, ExperimentSummary, InvestigationSummary } from "@/types/dojo.generated";
import type { SystemDocument } from "@/types/system";
import { dojoApi } from "./api";
import { experimentProgress } from "./experiments";
import { STATUS } from "./investigations";
import { CsvImportDialog, HistoryImportDialog } from "./DatasetImport";
import { useBulkDelete, useSelection } from "./listing";
import { ListTable, type ListColumn } from "./ListTable";
import { formatInstant, formatShortDate, formatShortSpan, formatSpan } from "./model";
import { InvestigationDialog } from "./InvestigationDialog";
import { LOCALE } from "@/lib/locale";

const ORIGIN = { csv: "CSV upload", history: "Recorded readings" } as const;

/**
 * The Dojo's front page shows datasets, experiments run over them,
 * and investigations that cite them.
 */
export type DojoView = "datasets" | "experiments" | "investigations" | "graphs";
const MODES: { id: DojoView; label: string }[] = [{ id: "datasets", label: "Datasets" },
  { id: "experiments", label: "Experiments" }, { id: "investigations", label: "Investigations" }, { id: "graphs", label: "Graphs" }];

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
const EXPERIMENT_COLUMNS: ListColumn<ExperimentSummary>[] = [
  { id: "arms", label: "Arms", numeric: true, sort: row => row.arms, cell: row => row.arms, unit: row => plural(row.arms, "arm", "arms") },
  { id: "datasets", label: "Datasets", numeric: true, sort: row => row.datasets, cell: row => row.datasets,
    unit: row => plural(row.datasets, "dataset", "datasets") },
  created()];
const INVESTIGATION_COLUMNS: ListColumn<InvestigationSummary>[] = [
  { id: "status", label: "Status", sort: row => row.status, cell: row => <span className={`dj-status dj-status--${row.status}`}>{STATUS[row.status].label}</span> },
  { id: "entries", label: "Entries", numeric: true, sort: row => Object.values(row.entries).reduce((a, b) => a + b, 0),
    cell: row => Object.values(row.entries).reduce((a, b) => a + b, 0), unit: () => "entries" },
  { id: "updated", label: "Last entry", wide: true, sort: row => row.updated_at,
    cell: row => <time dateTime={row.updated_at} title={formatInstant(row.updated_at)}>{formatShortDate(row.updated_at)}</time> },
];
const NEWEST = { column: "created", descending: true };

export function DatasetList({ view, viewHref, datasetHref, experimentHref, investigationHref, onCreated, document, graphs }: {
  view: DojoView;
  viewHref: (view: DojoView) => string;
  datasetHref: (id: string) => string;
  experimentHref: (id: string) => string;
  investigationHref: (id: string) => string;
  onCreated: (dataset: DatasetView) => void;
  document?: SystemDocument;
  /** What the Graphs view shows: the graph composer. */
  graphs?: ReactNode;
}) {
  const { can } = useAuth();
  const editable = can("use_dojo");
  const [loaded, setDatasets] = useState<DatasetSummary[] | null>(null);
  const [error, setError] = useState("");
  const [allExperiments, setExperiments] = useState<ExperimentSummary[]>([]);
  const [investigations, setInvestigations] = useState<InvestigationSummary[]>([]);
  const [opening, setOpening] = useState(false);
  const [importing, setImporting] = useState<"csv" | "history" | null>(null);
  const [confirm, confirmation] = useConfirm();
  const navigate = useNavigate();
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const [page, experimentPage, investigationPage] = await Promise.all([dojoApi.datasets({ limit: 100 }, signal),
        dojoApi.experiments({ limit: 100 }, signal), dojoApi.investigations({ limit: 100 }, signal)]);
      if (!signal.aborted) {
        setDatasets(page.items); setExperiments(experimentPage.items); setInvestigations(investigationPage.items);
        setError("");
      }
    } catch (reason) {
      if (!signal.aborted) setError(getErrorMessage(reason));
    }
  }, []);
  const { reload } = usePollingLoop(load, { startImmediately: true });
  const removal = useBulkDelete(reload);
  const experiments = removal.kept(allExperiments);
  const datasets = loaded && removal.kept(loaded);
  const shown = view === "investigations" || view === "graphs" ? [] : view === "datasets" ? (datasets ?? []).map(item => item.id) : experiments.map(item => item.id);
  const selection = useSelection(shown);
  const pick = editable ? selection : undefined;
  const chosenExperiments = view === "experiments" ? experiments.filter(item => selection.chosen.has(item.id)) : [];
  const chosenDatasets = view === "datasets" ? (datasets ?? []).filter(item => selection.chosen.has(item.id)) : [];

  const removeChosen = async () => {
    const parts = [chosenExperiments.length && `${chosenExperiments.length} ${plural(chosenExperiments.length, "experiment", "experiments")}`,
      chosenDatasets.length && `${chosenDatasets.length} ${plural(chosenDatasets.length, "dataset", "datasets")}`].filter(Boolean);
    if (!await confirm({ title: `Delete ${parts.join(" and ")}?`,
      description: chosenDatasets.length
        ? "Datasets take their values, labels, runs and results with them. This cannot be undone."
        : "Their runs and results go with them; their datasets stay. This cannot be undone.",
      confirmLabel: "Delete", destructive: true })) return;
    selection.clear();
    await removal.remove([...chosenExperiments, ...chosenDatasets],
      () => dojoApi.deleteItems({ experiment_ids: chosenExperiments.map(item => item.id), dataset_ids: chosenDatasets.map(item => item.id) }));
  };

  const chosen = chosenExperiments.length + chosenDatasets.length;
  return <section className="dj-page" aria-label="Designs datasets">
    <header className="dj-header">
      <div><h1>Designs</h1>
        <p className="app-page-subtitle">Try detection designs on data you already have, before they monitor anything.</p></div>
      {editable && view === "investigations" && <div className="dj-actions">
        <button type="button" className="dj-primary" onClick={() => setOpening(true)}>Ask a question</button></div>}
      {editable && view === "datasets" && <div className="dj-actions">
        <button type="button" className="dj-action" onClick={() => setImporting("csv")}>Upload CSV</button>
        <button type="button" className="dj-action" onClick={() => setImporting("history")}>Copy recorded readings</button>
      </div>}
    </header>
    <nav className="dj-mode" aria-label="Designs view">
      {MODES.map(item => <Link key={item.id} to={viewHref(item.id)} aria-current={view === item.id ? "page" : undefined}>
        {item.label}<span>{item.id === "datasets" ? datasets?.length ?? ""
          : item.id === "experiments" ? experiments.length : item.id === "investigations" ? investigations.length : ""}</span></Link>)}
    </nav>
    {error && view !== "graphs" && <p className="ex-banner ex-error" role="alert">{error}<button onClick={() => void reload()}>Retry</button></p>}
    {removal.error && <p className="dj-error" role="alert">{removal.error}</p>}
    {chosen > 0 && <div className="dj-selection" role="region" aria-label="Selection">
      <strong>{chosen} selected</strong>
      <Button variant="ghost" size="sm" className="dj-clear-selection" aria-label="Clear selection" onClick={selection.clear}><X size={14} /></Button>
      <Button variant="default" size="sm" className="dj-delete-selected" onClick={() => void removeChosen()}>
        Delete selected</Button>
    </div>}
    {view === "graphs" ? graphs
      : datasets === null && !error ? <p className="dj-loading" role="status">Loading…</p>
      : view === "investigations" ? investigations.length === 0 ? <div className="dj-empty"><h2>No investigations yet</h2>
        <p>An investigation is a question answered with evidence: the plan written first, the experiments and runs it rests on,
          the moments in a run someone looked at and judged, and a conclusion a member reviews. Agents keep them with the
          investigate tool; ask a question here to start one.</p></div>
        : <ListTable label="Investigations" rows={investigations} rowId={item => item.id} name={item => item.question}
          href={item => investigationHref(item.id)}
          note={item => item.created_by_agent && <small>by agent {item.created_by_agent}</small>}
          columns={INVESTIGATION_COLUMNS} initial={{ column: "updated", descending: true }} />
      : view === "experiments" ? experiments.length === 0 ? <div className="dj-empty"><h2>No experiments yet</h2>
        <p>An experiment runs several designs over one or more datasets, with their settings varied and repeated over seeds, and shows
          the results as one table. Agents start them with the run_experiment tool; anyone else through the API.</p></div>
        : <ListTable label="Experiments" rows={experiments} rowId={item => item.id} name={item => item.name} href={item => experimentHref(item.id)}
          note={item => <small>{[experimentProgress(item), item.created_by_agent && `by agent ${item.created_by_agent}`].filter(Boolean).join(" · ")}</small>}
          columns={EXPERIMENT_COLUMNS} initial={NEWEST} selection={pick} />
      : datasets?.length === 0 ? <div className="dj-empty"><h2>No datasets yet</h2>
        <p>{editable ? "Upload a CSV file, or copy recorded readings from your sources." : "Datasets appear here when a member adds them."}</p></div>
        : datasets && <ListTable label="Datasets" rows={datasets} rowId={item => item.id} name={item => item.name} href={item => datasetHref(item.id)}
          note={item => <small>{[ORIGIN[item.origin], item.series_count > 1 && `${item.series_count} series`,
            item.labels_hidden && "labels hidden"].filter(Boolean).join(" · ")}</small>}
          columns={DATASET_COLUMNS} initial={NEWEST} selection={pick} />}
    <CsvImportDialog open={importing === "csv"} onOpenChange={open => setImporting(open ? "csv" : null)} onCreated={onCreated} />
    <HistoryImportDialog open={importing === "history"} onOpenChange={open => setImporting(open ? "history" : null)}
      onCreated={onCreated} document={document} />
    <InvestigationDialog open={opening} onOpenChange={setOpening} onCreated={made => navigate(investigationHref(made.id))} />
    {confirmation}
  </section>;
}
