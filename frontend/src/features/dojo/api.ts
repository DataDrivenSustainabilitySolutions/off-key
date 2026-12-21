import { apiClient, apiUtils } from "@/lib/api-client";
import type {
  CsvImportQuery, DatasetChange, DatasetFromHistory, DatasetListPage, DatasetListQuery, DatasetPointsPage, DatasetPointsQuery, DatasetView, DojoDeletion, DojoDeletionResult, LabelBatch, LabelChange, LabelCreate, LabelList, LabelRule, LabelSuggestionList, LabelSuggestionQuery, LabelView, PendingLabelAccept, PendingLabelDismiss, PendingLabelList, PendingLabelsMade,
} from "@/types/dojo.generated";

const base = "/v1/dojo";
const segment = encodeURIComponent;
const dataset = (id: string) => `${base}/datasets/${segment(id)}`;
// An upload may be 100 MB; the server copies it in one transaction.
const UPLOAD_TIMEOUT_MS = 10 * 60_000;

export const dojoApi = {
  datasets: (query: DatasetListQuery = {}, signal?: AbortSignal) =>
    apiUtils.get<DatasetListPage>(`${base}/datasets`, { signal, params: query }),
  dataset: (id: string, signal?: AbortSignal) => apiUtils.get<DatasetView>(dataset(id), { signal }),
  exportDatasetCsv: async (id: string, includeLabels = false) => {
    const response = await apiClient.get<Blob>(`${dataset(id)}/csv`, {
      params: includeLabels ? { include_labels: true } : undefined,
      responseType: "blob",
      timeout: UPLOAD_TIMEOUT_MS,
    });
    return response.data;
  },
  importCsv: async (file: Blob, query: CsvImportQuery) => {
    const response = await apiClient.post<DatasetView>(`${base}/datasets/csv`, file, {
      params: query, timeout: UPLOAD_TIMEOUT_MS, headers: { "Content-Type": "text/csv" },
    });
    return response.data;
  },
  importHistory: (request: DatasetFromHistory) =>
    apiUtils.post<DatasetView>(`${base}/datasets/history`, request, { timeout: UPLOAD_TIMEOUT_MS }),
  changeDataset: (id: string, change: DatasetChange) => apiUtils.patch<DatasetView>(dataset(id), change),
  deleteDataset: (id: string) => apiUtils.delete<void>(dataset(id)),
  deleteItems: (request: DojoDeletion) => apiUtils.post<DojoDeletionResult>(`${base}/deletions`, request),
  points: (datasetId: string, seriesId: string, query: DatasetPointsQuery, signal?: AbortSignal) =>
    apiUtils.get<DatasetPointsPage>(`${dataset(datasetId)}/series/${segment(seriesId)}/points`,
      { signal, params: query }),

  labels: (datasetId: string, signal?: AbortSignal) =>
    apiUtils.get<LabelList>(`${dataset(datasetId)}/labels`, { signal }),
  labelSuggestions: (datasetId: string, query: LabelSuggestionQuery = {}, signal?: AbortSignal) =>
    apiUtils.get<LabelSuggestionList>(`${dataset(datasetId)}/label-suggestions`, { signal, params: query }),
  createLabel: (datasetId: string, label: LabelCreate) =>
    apiUtils.post<LabelView>(`${dataset(datasetId)}/labels`, label),
  createLabels: (datasetId: string, batch: LabelBatch) =>
    apiUtils.post<LabelList>(`${dataset(datasetId)}/labels/batch`, batch),
  changeLabel: (datasetId: string, labelId: string, change: LabelChange) =>
    apiUtils.patch<LabelView>(`${dataset(datasetId)}/labels/${segment(labelId)}`, change),
  deleteLabel: (datasetId: string, labelId: string) =>
    apiUtils.delete<void>(`${dataset(datasetId)}/labels/${segment(labelId)}`),
  pendingLabels: (datasetId: string, signal?: AbortSignal) =>
    apiUtils.get<PendingLabelList>(`${dataset(datasetId)}/pending-labels`, { signal }),
  proposeLabelsByRule: (datasetId: string, rule: LabelRule) =>
    apiUtils.post<PendingLabelsMade>(`${dataset(datasetId)}/pending-labels/by-rule`, rule),
  acceptPendingLabels: (datasetId: string, choice: PendingLabelAccept) =>
    apiUtils.post<LabelList>(`${dataset(datasetId)}/pending-labels/accept`, choice),
  dismissPendingLabels: (datasetId: string, dismissal: PendingLabelDismiss) =>
    apiUtils.post<void>(`${dataset(datasetId)}/pending-labels/dismiss`, dismissal),
};
