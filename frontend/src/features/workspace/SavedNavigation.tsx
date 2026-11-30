import { useId, useMemo, type ReactNode } from "react";
import { ChevronRight, Pencil } from "lucide-react";
import { useNow } from "@/hooks/use-now";
import { AnomalyCount, SourceDot } from "@/components/source-state/SourceDot";
import type { ExplorerNode } from "@/domain/system/navigationIndex";
import { scopeReadingIds } from "@/domain/system/collectionRules";
import { isReadingLeaf } from "@/domain/system/readingActivity";
import { anomalyCount, readingState, readingWatchers } from "@/domain/system/sourceState";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { useLiveStatus } from "./use-live-status";
import { catalogueLocation } from "./catalogue-tree";
import { useCatalogue } from "./catalogue-context";
import type { SidebarSection } from "./preferences";

/** A sidebar category whose items fold away under its heading. */
function Category({ section, title, count, children }: { section: SidebarSection; title: string; count: number; children: ReactNode }) {
  const { sectionOpen, setSectionOpen } = useCatalogue();
  const body = useId();
  const open = sectionOpen(section);
  return <section className="app-sidebar-category" aria-label={title}>
    <button type="button" className="app-sidebar-category-toggle" aria-expanded={open} aria-controls={body}
      onClick={() => setSectionOpen(section, !open)}>
      <span className="app-sidebar-heading">{title}</span>
      <span className="app-sidebar-count" aria-label={`${count} ${count === 1 ? "item" : "items"}`}>{count}</span>
      <ChevronRight className="app-sidebar-chevron" size={14} aria-hidden="true" />
    </button>
    <ul id={body} className="app-sidebar-items" hidden={!open}>{children}</ul>
  </section>;
}

/**
 * Favourites and shared collections. A favourite shows its source, as a catalogue
 * row does. A collection narrows the catalogue tree to its members and changes
 * nothing on the page.
 */
export function SavedNavigation({ onNavigate }: { onNavigate?: () => void }) {
  const { document, index, favourites, selected, selectSource, collection, showCollection, setQuery, system, editingLocked, openEditor,
    telemetry, previewStreamIds } = useCatalogue();
  const { services } = useMonitoringServices(true);
  const watchers = useMemo(() => readingWatchers(services), [services]);
  const activity = useMemo(() => ({ telemetry, liveStreamIds: previewStreamIds, runtime: system.snapshot?.runtime }),
    [telemetry, previewStreamIds, system.snapshot?.runtime]);
  const liveStatus = useLiveStatus(telemetry);
  const streams = useMemo(() => new Map(document.readings.map(stream => [stream.id, stream])), [document.readings]);
  const starred = favourites.flatMap(item => {
    if (item.kind === "monitor") return [];
    const node = index.nodes.get(index.objectKeys.get(item.id)?.[0] ?? "");
    if (!node || (item.kind === "reading") !== (node.entityKind === "stream")) return [];
    return [{ item, node, label: item.kind === "reading" ? streams.get(item.id)?.label ?? node.label : node.label }];
  });
  const now = useNow(1000, starred.some(({ node }) => isReadingLeaf(node)));
  const open = (node: ExplorerNode) => { selectSource(node); onNavigate?.(); };
  const anomalies = (nodes: ExplorerNode[]) => anomalyCount(nodes.flatMap(node => scopeReadingIds(index, node)), watchers);
  return <>
    {starred.length > 0 && <Category section="favourites" title="Pinned" count={starred.length}>
      {starred.map(({ item, node, label }) => <li key={`${item.kind}:${item.id}`}>
        <button type="button" className="app-sidebar-item" aria-current={selected?.key === node.key ? "true" : undefined}
          title={[label, catalogueLocation(index, node)].filter(Boolean).join(" — ")} onClick={() => open(node)}>
          {isReadingLeaf(node) ? <SourceDot {...readingState(node, activity, liveStatus, now, watchers)} /> : <span className="source-dot-space" />}
          <span>{label}</span><AnomalyCount count={anomalies([node])} />
        </button>
      </li>)}
    </Category>}
    {document.groups.length > 0 && <Category section="collections" title="Collections" count={document.groups.length}>
      {document.groups.map(group => <li key={group.id} className="app-sidebar-collection">
        <button type="button" className="app-sidebar-item" aria-pressed={collection?.id === group.id}
          aria-label={`Show collection ${group.label}`} title={`${group.label}: show its ${group.member_ids.length} sources in the catalogue`}
          onClick={() => { setQuery(""); showCollection(collection?.id === group.id ? null : group.id); }}>
          <span>{group.label}</span><AnomalyCount count={anomalies(group.member_ids.flatMap(id => {
            const node = index.nodes.get(index.objectKeys.get(id)?.[0] ?? "");
            return node ? [node] : [];
          }))} />
        </button>
        {system.canEdit && <button type="button" className="app-sidebar-toggle" aria-label={`Edit collection ${group.label}`}
          title="Edit collection" disabled={system.saving || editingLocked} onClick={() => { openEditor("group", group.id); onNavigate?.(); }}>
          <Pencil size={13} aria-hidden="true" />
        </button>}
      </li>)}
    </Category>}
  </>;
}
