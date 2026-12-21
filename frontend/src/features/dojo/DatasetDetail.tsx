import { useCallback, useState } from "react";
import { useAuth } from "@/auth/AuthContext";
import { Download, Eye, EyeOff, MessageSquare, Trash2 } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { Breadcrumb } from "@/components/Breadcrumb";
import { InlineName } from "@/components/InlineName";
import { useConfirm } from "@/hooks/use-confirm";
import { useDetailDocumentTitle } from "@/hooks/use-document-title";
import { usePollingLoop } from "@/hooks/use-polling";
import { getErrorMessage } from "@/lib/errors";
import type { DatasetView, LabelView } from "@/types/dojo.generated";
import { dojoApi } from "./api";
import { LabelsPanel } from "./LabelsPanel";
import { formatShortSpan, injectedFaults } from "./model";
import { LOCALE } from "@/lib/locale";

const ORIGIN = { csv: "CSV upload", history: "Recorded readings" } as const;

export function DatasetDetail({ id, listHref, onDeleted }: {
  id: string;
  onDeleted: () => void;
  listHref: string;
}) {
  const { can } = useAuth();
  const editable = can("use_dojo");
  const canChat = can("manage_monitors");
  const [dataset, setDataset] = useState<DatasetView | null>(null);
  const [labels, setLabels] = useState<LabelView[]>([]);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [togglingHidden, setTogglingHidden] = useState(false);
  const [confirm, confirmation] = useConfirm();
  const navigate = useNavigate();
  const name = dataset?.name ?? "Dataset";
  useDetailDocumentTitle(name, false, "Designs");

  const loadDataset = useCallback(async (signal: AbortSignal) => {
    try {
      const [view, labelList] = await Promise.all([dojoApi.dataset(id, signal), dojoApi.labels(id, signal)]);
      if (signal.aborted) return;
      setDataset(view); setLabels(labelList.items); setError("");
    } catch (reason) {
      if (!signal.aborted) setError(getErrorMessage(reason));
    }
  }, [id]);
  const datasetLoop = usePollingLoop(loadDataset, { startImmediately: true });
  const reloadLabels = useCallback(async () => {
    setLabels((await dojoApi.labels(id)).items);
  }, [id]);

  const rename = async (next: string) => { setDataset(await dojoApi.changeDataset(id, { name: next })); };
  const exportCsv = async () => {
    setExporting(true); setActionError("");
    try {
      const url = URL.createObjectURL(await dojoApi.exportDatasetCsv(id, labels.length > 0));
      const link = document.createElement("a");
      link.href = url;
      link.download = `dataset-${id}.csv`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (reason) {
      setActionError(getErrorMessage(reason));
    } finally {
      setExporting(false);
    }
  };
  const toggleLabelsHidden = async () => {
    if (!dataset) return;
    setTogglingHidden(true); setActionError("");
    try {
      setDataset(await dojoApi.changeDataset(id, { labels_hidden: !dataset.labels_hidden }));
    } catch (reason) {
      setActionError(getErrorMessage(reason));
    } finally {
      setTogglingHidden(false);
    }
  };
  const remove = async () => {
    if (!dataset || !await confirm({
      title: `Delete ${dataset.name}?`,
      description: "Its values and labels go with it. This cannot be undone.",
      confirmLabel: "Delete dataset", destructive: true,
    })) return;
    try { await dojoApi.deleteDataset(id); onDeleted(); }
    catch (reason) { setActionError(getErrorMessage(reason)); }
  };

  if (!dataset) return <section className="dj-page">
    <Breadcrumb steps={[{ label: "Designs", onClick: () => navigate("/designs") }]} current="Dataset" />
    {error ? <p className="ex-banner ex-error" role="alert">{error}<button onClick={() => void datasetLoop.reload()}>Retry</button></p>
      : <p className="dj-loading" role="status">Loading dataset…</p>}
  </section>;
  const faults = injectedFaults(dataset.source);
  const meta = [ORIGIN[dataset.origin], `${dataset.point_count.toLocaleString(LOCALE)} values`,
    ...(dataset.series.length > 1 ? [`${dataset.series.length} series`] : []),
    formatShortSpan(dataset.start_at, dataset.end_at),
    ...(faults ? [`injected faults ${faults}`] : []),
    ...(dataset.labels_hidden ? ["labels hidden from agents"] : [])];
  return <section className="dj-page dj-detail" aria-label={`Dataset ${dataset.name}`}>
    <Breadcrumb steps={[{ label: "Designs", onClick: () => navigate("/designs") },
      { label: "Datasets", onClick: () => navigate(listHref) }]} current={dataset.name} />
    <div className="dj-detail-header">
      <div><h1><InlineName value={dataset.name} onSave={rename} editable={editable} ariaLabel="Rename dataset" /></h1>
        <p className="dj-meta">{dataset.description && <>{dataset.description}<br /></>}{meta.join(" · ")}</p></div>
      <div className="dj-detail-actions">
        {canChat && <button type="button" className="dj-action"
          onClick={() => navigate(`/chat?dataset=${encodeURIComponent(dataset.id)}&label=${encodeURIComponent(dataset.name)}`)}>
          <MessageSquare size={15} /> Ask in chat
        </button>}
        <button type="button" className="dj-action" disabled={exporting} onClick={() => void exportCsv()}>
          <Download size={15} /> {exporting ? "Exporting…" : "Export CSV"}
        </button>
        {editable && <>
          <button type="button" className="dj-action" aria-pressed={dataset.labels_hidden} disabled={togglingHidden}
            title="Keep labels and label-scored metrics hidden from agent keys" onClick={() => void toggleLabelsHidden()}>
            {dataset.labels_hidden ? <EyeOff size={15} /> : <Eye size={15} />}
            {dataset.labels_hidden ? "Labels hidden from agents" : "Hide labels from agents"}
          </button>
          <button type="button" className="dj-action" aria-label="Delete dataset" title="Delete dataset" onClick={() => void remove()}><Trash2 size={15} /></button>
        </>}
      </div>
    </div>
    {actionError && <p className="dj-error" role="alert">{actionError}</p>}
    {error && <p className="ex-banner ex-error" role="alert">{error}</p>}
    <LabelsPanel dataset={dataset} labels={labels} onLabelsChange={reloadLabels} />
    {confirmation}
  </section>;
}
