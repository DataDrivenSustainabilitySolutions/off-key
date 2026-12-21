import { apiUtils, type ApiRequestOptions } from "@/lib/api-client";
import type {
  ComponentGraphMonitorCreate,
  ComponentGraphMonitorStarted,
  GraphReplayCreate,
  GraphReplayView,
  HostBuiltinComponentView,
  HostModelStatus,
  HostModelsView,
  LibraryComponentSummary,
  LibraryComponentView,
  PromotionView,
  ReviewDecision,
  ReviewRequest,
  SavedGraphCreate,
  SavedGraphSummary,
  SavedGraphUpdate,
  SavedGraphView,
} from "@/types/api.generated";
import type { MonitorDetail } from "@/types/pipelines.generated";
import type { LibraryEntry } from "./graph";

const COMPONENTS_ENDPOINT = "/v1/components";
const HOST_MODELS_ENDPOINT = "/v1/components/host-models";
const GRAPHS_ENDPOINT = "/v1/components/graphs";
const MONITORS_ENDPOINT = "/v1/monitors/component-graph";
const MONITOR_DETAIL_ENDPOINT = "/v1/monitors";

type RawCard = LibraryEntry["card"];

function isCard(value: unknown): value is RawCard {
  if (!value || typeof value !== "object") return false;
  const card = value as Partial<RawCard>;
  return (
    typeof card.title === "string" &&
    typeof card.description === "string" &&
    typeof card.role === "string" &&
    typeof card.category === "string" &&
    typeof card.version === "string" &&
    Array.isArray(card.inputs) &&
    Array.isArray(card.outputs) &&
    Array.isArray(card.settings) &&
    typeof card.learns === "boolean"
  );
}

/** Convert a built server component into the composer's library entry format. */
export function toLibraryEntry(view: LibraryComponentView): LibraryEntry | null {
  if (view.build_state !== "built" || !view.wasm_digest || !isCard(view.card)) {
    return null;
  }
  const version = view.card.version || String(view.version);
  return {
    component: `${view.name}@${version}`,
    digest: view.wasm_digest,
    card: view.card,
    author: { kind: view.written_by, name: view.author_name },
    builtIn: false,
    runtime: "wasm",
    source: { path: `components/${view.name}/src/lib.rs`, text: view.source },
    id: view.id,
    stage: view.stage,
    reviewedFor: view.reviewed_for,
    promotions: view.promotions,
  };
}

function hostBuiltinToLibraryEntry(view: HostBuiltinComponentView): LibraryEntry | null {
  if (!isCard(view.card)) return null;
  return {
    component: view.component,
    digest: view.digest,
    card: view.card,
    author: { kind: "member", name: "Aberration model service" },
    builtIn: true,
    runtime: view.runtime,
    source: {
      path: "components/host/src/builtin_remote.rs",
      text: "// Host-backed component executed through the model inference service.",
    },
  };
}

/** Merge built-in fixture entries with live library entries from the API. */
export function mergeLibraryEntries(builtIn: LibraryEntry[], live: LibraryEntry[]): LibraryEntry[] {
  const byComponent = new Map<string, LibraryEntry>();
  for (const entry of builtIn) byComponent.set(entry.component, entry);
  for (const entry of live) byComponent.set(entry.component, entry);
  return [...byComponent.values()];
}

export const composerApi = {
  listComponents: (options?: ApiRequestOptions) =>
    apiUtils.get<LibraryComponentSummary[]>(COMPONENTS_ENDPOINT, options),

  listHostModels: (options?: ApiRequestOptions) =>
    apiUtils.get<HostModelsView>(HOST_MODELS_ENDPOINT, options),

  downloadHostModel: (model: string, options?: ApiRequestOptions) =>
    apiUtils.post<HostModelStatus>(`${HOST_MODELS_ENDPOINT}/download`, { model }, options),

  getComponent: (id: string, options?: ApiRequestOptions) =>
    apiUtils.get<LibraryComponentView>(`${COMPONENTS_ENDPOINT}/${encodeURIComponent(id)}`, options),

  requestReview: (id: string, payload: ReviewRequest, options?: ApiRequestOptions) =>
    apiUtils.post<PromotionView>(`${COMPONENTS_ENDPOINT}/${encodeURIComponent(id)}/reviews`, payload, options),

  decideReview: (id: string, promotionId: number, payload: ReviewDecision, options?: ApiRequestOptions) =>
    apiUtils.post<PromotionView>(
      `${COMPONENTS_ENDPOINT}/${encodeURIComponent(id)}/reviews/${promotionId}`,
      payload,
      options,
    ),

  /** Load all built components and host-backed models from the backend library. */
  async loadLiveLibraryEntries(options?: ApiRequestOptions): Promise<LibraryEntry[]> {
    const [componentsResult, hostModelsResult] = await Promise.allSettled([
      composerApi.listComponents(options),
      composerApi.listHostModels(options),
    ]);
    const entries: LibraryEntry[] = [];
    if (hostModelsResult.status === "fulfilled") {
      for (const item of hostModelsResult.value.components) {
        const entry = hostBuiltinToLibraryEntry(item);
        if (entry) entries.push(entry);
      }
    }
    if (componentsResult.status === "fulfilled") {
      const built = componentsResult.value.filter(
        item => item.build_state === "built" && Boolean(item.wasm_digest),
      );
      if (built.length > 0) {
        const results = await Promise.allSettled(
          built.map(item => composerApi.getComponent(item.id, options)),
        );
        for (const result of results) {
          if (result.status !== "fulfilled") continue;
          const entry = toLibraryEntry(result.value);
          if (entry) entries.push(entry);
        }
      }
    }
    return entries;
  },

  getMonitor: (id: string, options?: ApiRequestOptions) =>
    apiUtils.get<MonitorDetail>(`${MONITOR_DETAIL_ENDPOINT}/${encodeURIComponent(id)}`, options),

  startMonitor: (payload: ComponentGraphMonitorCreate, options?: ApiRequestOptions) =>
    apiUtils.post<ComponentGraphMonitorStarted>(MONITORS_ENDPOINT, payload, options),

  listSavedGraphs: (options?: ApiRequestOptions) =>
    apiUtils.get<SavedGraphSummary[]>(GRAPHS_ENDPOINT, options),

  getSavedGraph: (id: string, options?: ApiRequestOptions) =>
    apiUtils.get<SavedGraphView>(`${GRAPHS_ENDPOINT}/${encodeURIComponent(id)}`, options),

  createSavedGraph: (payload: SavedGraphCreate, options?: ApiRequestOptions) =>
    apiUtils.post<SavedGraphView>(GRAPHS_ENDPOINT, payload, options),

  updateSavedGraph: (id: string, payload: SavedGraphUpdate, options?: ApiRequestOptions) =>
    apiUtils.put<SavedGraphView>(`${GRAPHS_ENDPOINT}/${encodeURIComponent(id)}`, payload, options),

  deleteSavedGraph: (id: string, options?: ApiRequestOptions) =>
    apiUtils.delete<void>(`${GRAPHS_ENDPOINT}/${encodeURIComponent(id)}`, options),

  replayGraph: (payload: GraphReplayCreate, options?: ApiRequestOptions) =>
    apiUtils.post<GraphReplayView>(`${COMPONENTS_ENDPOINT}/replay-graph`, payload, options),
};
