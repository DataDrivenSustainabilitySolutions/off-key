import { useNavigate, useSearchParams } from "react-router-dom";
import { useDocumentTitle } from "@/hooks/use-document-title";
import type { DatasetView } from "@/types/dojo.generated";
import { GraphComposer } from "../composer/GraphComposer";
import { useCatalogue } from "../workspace/catalogue-context";
import { DatasetDetail } from "./DatasetDetail";
import { DatasetList, type DojoView } from "./DatasetList";
import { useDesignsAccess, useDojoAccess } from "./access";
import "./dojo.css";

/** The Designs workspace: component graphs and recorded Dojo datasets with labels. */
export function DojoWorkspace() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const allowed = useDesignsAccess();
  const datasetsAllowed = useDojoAccess();
  const { document } = useCatalogue();
  const datasetId = params.get("dataset");
  const requestedView: DojoView = params.get("view") === "datasets" ? "datasets" : "graphs";
  const view: DojoView = requestedView === "datasets" && datasetsAllowed ? "datasets" : "graphs";
  const blocked = !allowed || (Boolean(datasetId) && !datasetsAllowed);
  const listTitle = view === "graphs" ? "Graphs" : "Datasets";
  useDocumentTitle(blocked ? "Access denied" : datasetId ? "Dataset" : listTitle, "Designs");
  const href = (next: Record<string, string | null>) => {
    const url = new URLSearchParams(params);
    for (const [key, value] of Object.entries(next)) {
      if (value === null) url.delete(key); else url.set(key, value);
    }
    const query = url.toString();
    return `/designs${query ? `?${query}` : ""}`;
  };
  const open = (dataset: DatasetView) => navigate(href({ view: null, dataset: dataset.id }));
  const datasetHref = (id: string) => href({ view: null, dataset: id });

  return <main className="ex-main-content" aria-label="Designs workspace">
    {blocked ? <div className="dj-empty"><h2>Designs are not open to you</h2>
      <p>Ask a member who manages members for a role with the “Manage monitors” or “Use Designs” permission.</p></div>
      : datasetId ? <DatasetDetail key={datasetId} id={datasetId}
        listHref={href({ view: "datasets", dataset: null })}
        onDeleted={() => navigate(href({ view: "datasets", dataset: null }), { replace: true })} />
      : <DatasetList view={view} canViewDatasets={datasetsAllowed}
        viewHref={next => href({ view: next === "graphs" ? null : next })} datasetHref={datasetHref}
        onCreated={open} document={document} graphs={<GraphComposer />} />}
  </main>;
}
