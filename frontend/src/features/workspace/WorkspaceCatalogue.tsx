import { useNow } from "@/hooks/use-now";
import { useDeferredValue, useMemo, type Ref } from "react";
import { onlineNavigationIndex } from "@/domain/system/onlineNavigation";
import { scopeReadingIds } from "@/domain/system/collectionRules";
import { anomalyCount, readingWatchers } from "@/domain/system/sourceState";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { CatalogueBrowser } from "./CatalogueBrowser";
import { catalogueRoots, catalogueSearchRows, catalogueTreeRows } from "./catalogue-tree";
import { useCatalogue } from "./catalogue-context";
import { useLiveStatus } from "./use-live-status";

/** The catalogue category of the sidebar, bound to the shared catalogue state. */
export function WorkspaceCatalogue({ onDismiss, searchRef }: { onDismiss?: () => void; searchRef?: Ref<HTMLInputElement> }) {
  const { document, index, system, telemetry, previewStreamIds, selected, query, setQuery, positions,
    preferences, setPreferences, expanded, setExpanded, collapseAll, collection, showCollection, selectSource, openEditor, editingLocked } = useCatalogue();
  const onlineOnly = preferences.onlineOnly ?? false;
  const now = useNow(1000, onlineOnly);
  const liveStatus = useLiveStatus(telemetry, onlineOnly);
  const activity = useMemo(() => ({ telemetry, liveStreamIds: previewStreamIds, runtime: system.snapshot?.runtime }), [telemetry, previewStreamIds, system.snapshot?.runtime]);
  const visibleIndex = useMemo(() => onlineOnly ? onlineNavigationIndex(index, activity, liveStatus, now) : index,
    [onlineOnly, index, activity, liveStatus, now]);
  const deferredQuery = useDeferredValue(query);
  const streams = useMemo(() => new Map(document.readings.map(stream => [stream.id, stream])), [document.readings]);
  const searching = !!deferredQuery.trim();
  const { services } = useMonitoringServices(true);
  const watchers = useMemo(() => readingWatchers(services), [services]);
  const listed = useMemo(() => searching ? catalogueSearchRows(visibleIndex, deferredQuery, streams)
    : catalogueTreeRows(visibleIndex, catalogueRoots(visibleIndex, collection), expanded, streams),
  [searching, visibleIndex, deferredQuery, streams, collection, expanded]);
  // An open branch leaves the count to its rows, so a number shows once on each path.
  const rows = useMemo(() => listed.map(row => row.expanded ? row
    : { ...row, anomalies: anomalyCount(scopeReadingIds(index, row.node), watchers) }),
    [listed, index, watchers]);
  const collections = useMemo(() => document.groups.map(group => {
    const memberNodes = group.member_ids.flatMap(id => {
      const node = index.nodes.get(index.objectKeys.get(id)?.[0] ?? "");
      return node ? [node] : [];
    });
    return {
      id: group.id,
      label: group.label,
      count: group.member_ids.length,
      anomalies: anomalyCount(memberNodes.flatMap(node => scopeReadingIds(index, node)), watchers),
      active: collection?.id === group.id,
    };
  }), [document.groups, index, watchers, collection?.id]);
  const viewKey = searching ? `search:${JSON.stringify([deferredQuery, onlineOnly])}`
    : `tree:${JSON.stringify([collection?.id ?? null, onlineOnly])}`;
  const emptyCatalogue = !document.brokers.length && !document.readings.length && !document.devices.length;
  const loading = system.status === "loading" && !system.document;
  const error = !system.document && system.status === "unavailable" ? `The catalogue could not be loaded. ${system.error}`.trim() : undefined;
  return <CatalogueBrowser rows={rows} viewKey={viewKey} query={query} resultsQuery={deferredQuery} selectedKey={selected?.key ?? null}
    positions={positions} loading={loading} error={error} searchRef={searchRef}
    collection={collection ? {
      label: collection.label,
      onClear: () => showCollection(null),
      onEdit: system.canEdit && !system.saving && !editingLocked ? () => { openEditor("group", collection.id); onDismiss?.(); } : undefined,
    } : undefined}
    collections={collections.length ? {
      items: collections,
      canEdit: system.canEdit,
      editDisabled: system.saving || editingLocked,
      onSelect: id => { setQuery(""); showCollection(id); },
      onEdit: id => { openEditor("group", id); onDismiss?.(); },
    } : undefined}
    activity={activity} watchers={watchers} onlineOnly={onlineOnly}
    onOnlineOnlyChange={value => { setPreferences(previous => ({ ...previous, onlineOnly: value })); }}
    onQuery={setQuery}
    onOpen={node => { selectSource(node); onDismiss?.(); }}
    onToggle={row => setExpanded(row.node.key, !row.expanded)}
    onCollapseAll={collapseAll}
    emptyMessage={searching ? (onlineOnly ? "No recently active matches." : "No matches.")
      : onlineOnly ? "No recently active topics." : collection ? "This collection has no sources." : emptyCatalogue ? "No sources yet." : "No items here."}
    emptyAction={onlineOnly ? { label: "Show all topics", onClick: () => setPreferences(previous => ({ ...previous, onlineOnly: false })) }
      : emptyCatalogue && !collection && !searching && system.canEdit ? { label: "Add broker", onClick: () => { onDismiss?.(); openEditor("connection"); } }
        : undefined} />;
}
