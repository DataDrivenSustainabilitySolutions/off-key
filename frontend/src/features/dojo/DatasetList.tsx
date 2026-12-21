import { useCallback, useState, type ReactNode } from "react";
import { useAuth } from "@/auth/AuthContext";
import { X } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/hooks/use-confirm";
import { usePollingLoop } from "@/hooks/use-polling";
import { getErrorMessage } from "@/lib/errors";
import type { DatasetSummary, DatasetView } from "@/types/dojo.generated";
import type { SystemDocument } from "@/types/system";
import { dojoApi } from "./api";
import { CsvImportDialog, HistoryImportDialog } from "./DatasetImport";
import { useBulkDelete, useSelection } from "./listing";
import { ListTable, type ListColumn } from "./ListTable";
import { formatInstant, formatShortDate, formatShortSpan, formatSpan } from "./model";
import { LOCALE } from "@/lib/locale";

const ORIGIN = { csv: "CSV upload", history: "Recorded readings" } as const;

export type DojoView = "graphs" | "datasets";
const MODES: { id: DojoView; label: string }[] = [
  { id: "graphs", label: "Graphs" },
  { id: "datasets", label: "Datasets" },
];

const plural = (count: number, one: string, many: string) => count === 1 ? one : many;
const created = <Row extends { created_at: string }>(): ListColumn<Row> => ({
  id: "created", label: "Created", wide: true, sort: row => row.created_at,
  cell: row => <time dateTime={row.created_at} title={formatInstant(row.created_at)}>{formatShortDate(row.created_at)}</time>,
});
const values: ListColumn<DatasetSummary> = {
  id: "values", label: "Values", numeric: true, sort: row => row.point_count,
  cell: row => row.point_count.toLocaleString(LOCALE), unit: () => "values",
};
const DATASET_COLUMNS: ListColumn<DatasetSummary>[] = [
  values,
  {
    id: "span", label: "Time span", sort: row => row.start_at ?? "",
    cell: row => <span title={formatSpan(row.start_at, row.end_at)}>{formatShortSpan(row.start_at, row.end_at)}</span>,
  },
  created(),
];
const NEWEST = { column: "created", descending: true };

export function DatasetList({ view, canViewDatasets = true, viewHref, datasetHref, onCreated, document, graphs }: {
  view: DojoView;
  canViewDatasets?: boolean;
  viewHref: (view: DojoView) => string;
  datasetHref: (id: string) => string;
  onCreated: (dataset: DatasetView) => void;
  document?: SystemDocument;
  graphs?: ReactNode;
}) {
  const { can } = useAuth();
  const editable = can("use_dojo");
  const [loaded, setDatasets] = useState<DatasetSummary[] | null>(null);
  const [error, setError] = useState("");
  const [importing, setImporting] = useState<"csv" | "history" | null>(null);
  const [confirm, confirmation] = useConfirm();
  const load = useCallback(async (signal: AbortSignal) => {
    if (!canViewDatasets || view !== "datasets") return;
    try {
      const page = await dojoApi.datasets({ limit: 100 }, signal);
      if (!signal.aborted) {
        setDatasets(page.items);
        setError("");
      }
    } catch (reason) {
      if (!signal.aborted) setError(getErrorMessage(reason));
    }
  }, [canViewDatasets, view]);
  const { reload } = usePollingLoop(load, { startImmediately: true });
  const removal = useBulkDelete(reload);
  const datasets = loaded && removal.kept(loaded);
  const shown = view === "datasets" ? (datasets ?? []).map(item => item.id) : [];
  const selection = useSelection(shown);
  const pick = editable ? selection : undefined;
  const chosenDatasets = view === "datasets" ? (datasets ?? []).filter(item => selection.chosen.has(item.id)) : [];

  const removeChosen = async () => {
    if (!await confirm({
      title: `Delete ${chosenDatasets.length} ${plural(chosenDatasets.length, "dataset", "datasets")}?`,
      description: "Datasets take their values and labels with them. This cannot be undone.",
      confirmLabel: "Delete", destructive: true,
    })) return;
    selection.clear();
    await removal.remove(chosenDatasets,
      () => dojoApi.deleteItems({ dataset_ids: chosenDatasets.map(item => item.id) }));
  };

  const modes = canViewDatasets ? MODES : MODES.filter(item => item.id !== "datasets");

  return <section className="dj-page" aria-label="Designs datasets">
    <header className="dj-header">
      <div><h1>Designs</h1>
        <p className="app-page-subtitle">Build component graphs and manage recorded datasets before they monitor live data.</p></div>
      {editable && view === "datasets" && <div className="dj-actions">
        <button type="button" className="dj-action" onClick={() => setImporting("csv")}>Upload CSV</button>
        <button type="button" className="dj-action" onClick={() => setImporting("history")}>Copy recorded readings</button>
      </div>}
    </header>
    {modes.length > 1 && <nav className="dj-mode" aria-label="Designs view">
      {modes.map(item => <Link key={item.id} to={viewHref(item.id)} aria-current={view === item.id ? "page" : undefined}>
        {item.label}<span>{item.id === "datasets" ? datasets?.length ?? "" : ""}</span></Link>)}
    </nav>}
    {error && view !== "graphs" && <p className="ex-banner ex-error" role="alert">{error}<button onClick={() => void reload()}>Retry</button></p>}
    {removal.error && <p className="dj-error" role="alert">{removal.error}</p>}
    {chosenDatasets.length > 0 && <div className="dj-selection" role="region" aria-label="Selection">
      <strong>{chosenDatasets.length} selected</strong>
      <Button variant="ghost" size="sm" className="dj-clear-selection" aria-label="Clear selection" onClick={selection.clear}><X size={14} /></Button>
      <Button variant="default" size="sm" className="dj-delete-selected" onClick={() => void removeChosen()}>
        Delete selected</Button>
    </div>}
    {view === "graphs" ? graphs
      : datasets === null && !error ? <p className="dj-loading" role="status">Loading…</p>
      : datasets?.length === 0 ? <div className="dj-empty"><h2>No datasets yet</h2>
        <p>{editable ? "Upload a CSV file, or copy recorded readings from your sources." : "Datasets appear here when a member adds them."}</p></div>
      : datasets && <ListTable label="Datasets" rows={datasets} rowId={item => item.id} name={item => item.name} href={item => datasetHref(item.id)}
        note={item => <small>{[ORIGIN[item.origin], item.series_count > 1 && `${item.series_count} series`,
          item.labels_hidden && "labels hidden"].filter(Boolean).join(" · ")}</small>}
        columns={DATASET_COLUMNS} initial={NEWEST} selection={pick} />}
    <CsvImportDialog open={importing === "csv"} onOpenChange={open => setImporting(open ? "csv" : null)} onCreated={onCreated} />
    <HistoryImportDialog open={importing === "history"} onOpenChange={open => setImporting(open ? "history" : null)}
      onCreated={onCreated} document={document} />
    {confirmation}
  </section>;
}
