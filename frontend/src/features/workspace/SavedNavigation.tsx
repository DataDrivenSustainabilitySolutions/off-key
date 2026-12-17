import { useId, useMemo, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ChevronRight } from "lucide-react";
import { useNow } from "@/hooks/use-now";
import { AnomalyCount, SourceDot } from "@/components/source-state/SourceDot";
import type { ExplorerNode } from "@/domain/system/navigationIndex";
import { scopeReadingIds } from "@/domain/system/collectionRules";
import { isReadingLeaf } from "@/domain/system/readingActivity";
import { anomalyCount, readingState, readingWatchers } from "@/domain/system/sourceState";
import { buildMonitoringIndex, serviceName } from "@/domain/monitoring/serviceModel";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { serviceState } from "@/lib/monitor-state";
import type { ActiveService } from "@/types/monitoring";
import type { SourceState } from "@/types/source-state";
import { useLiveStatus } from "./use-live-status";
import { catalogueLocation } from "./catalogue-tree";
import { useCatalogue } from "./catalogue-context";
import type { SidebarSection } from "./preferences";

/** A sidebar category whose items fold away under its heading. */
function Category({ section, title, children }: { section: SidebarSection; title: string; children: ReactNode }) {
  const { sectionOpen, setSectionOpen } = useCatalogue();
  const body = useId();
  const open = sectionOpen(section);
  return <section className="app-sidebar-category" aria-label={title}>
    <button type="button" className="app-sidebar-category-toggle" aria-expanded={open} aria-controls={body}
      onClick={() => setSectionOpen(section, !open)}>
      <span className="app-sidebar-heading">{title}</span>
      <ChevronRight className="app-sidebar-chevron" size={14} aria-hidden="true" />
    </button>
    <ul id={body} className="app-sidebar-items" hidden={!open}>{children}</ul>
  </section>;
}

function monitorDot(service: ActiveService): SourceState {
  const state = serviceState(service);
  const anomalies = service.alarms_24h ?? 0;
  if (anomalies > 0) {
    return { tone: "anomaly", filled: true, summary: anomalies === 1 ? "1 anomaly" : `${anomalies} anomalies`,
      label: `${state.label}. ${anomalies === 1 ? "1 anomaly" : `${anomalies} anomalies`} in the last 24 hours.` };
  }
  if (state.category === "attention") {
    return { tone: "problem", filled: false, summary: state.label, label: state.label };
  }
  if (state.category === "monitoring") {
    return { tone: "live", filled: !service.shadow, summary: state.label, label: state.label };
  }
  return { tone: state.category === "preparing" ? "live" : "off", filled: false, summary: state.label, label: state.label };
}

/**
 * Pinned readings, devices and monitors. Selecting a reading or device opens its
 * canonical source page; selecting a monitor opens it in Monitoring.
 */
export function SavedNavigation({ onNavigate }: { onNavigate?: () => void }) {
  const { document, index, favourites, selected, selectSource, system, telemetry, previewStreamIds } = useCatalogue();
  const location = useLocation();
  const navigate = useNavigate();
  const activeService = location.pathname === "/" ? new URLSearchParams(location.search).get("service") : null;
  const { services } = useMonitoringServices(true);
  const watchers = useMemo(() => readingWatchers(services), [services]);
  const monitoringIndex = useMemo(() => buildMonitoringIndex(document, system.snapshot?.runtime, services),
    [document, system.snapshot?.runtime, services]);
  const servicesById = useMemo(() => new Map(services.map(service => [service.id, service])), [services]);
  const activity = useMemo(() => ({ telemetry, liveStreamIds: previewStreamIds, runtime: system.snapshot?.runtime }),
    [telemetry, previewStreamIds, system.snapshot?.runtime]);
  const liveStatus = useLiveStatus(telemetry);
  const streams = useMemo(() => new Map(document.readings.map(stream => [stream.id, stream])), [document.readings]);
  type StarredEntry =
    | { kind: "monitor"; id: string; service: ActiveService; label: string }
    | { kind: "reading" | "device"; id: string; node: ExplorerNode; label: string };
  const starred = favourites.flatMap<StarredEntry>(item => {
    if (item.kind === "monitor") {
      const service = servicesById.get(item.id);
      if (!service) return [];
      const label = serviceName(service, monitoringIndex.inputs.get(service.id) ?? []);
      return [{ kind: "monitor", id: item.id, service, label }];
    }
    const node = index.nodes.get(index.objectKeys.get(item.id)?.[0] ?? "");
    if (!node || (item.kind === "reading") !== (node.entityKind === "stream")) return [];
    return [{ kind: item.kind, id: item.id, node, label: item.kind === "reading" ? streams.get(item.id)?.label ?? node.label : node.label }];
  });
  const now = useNow(1000, starred.some(entry => entry.kind !== "monitor" && isReadingLeaf(entry.node)));
  const openNode = (node: ExplorerNode) => { selectSource(node); onNavigate?.(); };
  const openMonitor = (id: string) => { navigate(`/?service=${encodeURIComponent(id)}`); onNavigate?.(); };
  const anomalies = (nodes: ExplorerNode[]) => anomalyCount(nodes.flatMap(node => scopeReadingIds(index, node)), watchers);
  const describedBy = useId();
  const spoken = (count: number) => count ? `, ${count === 1 ? "1 anomaly" : `${count} anomalies`}` : "";
  if (!starred.length) return null;
  return <Category section="favourites" title="Pinned">
    {starred.map(entry => {
      if (entry.kind === "monitor") {
        const state = monitorDot(entry.service);
        const count = entry.service.shadow ? 0 : entry.service.alarms_24h ?? 0;
        return <li key={`monitor:${entry.id}`}>
          <button type="button" className="app-sidebar-item" aria-current={activeService === entry.id ? "true" : undefined}
            aria-label={`${entry.label}${spoken(count)}`} aria-describedby={`${describedBy}-m-${entry.id}`}
            title={`${entry.label} — Monitor`} onClick={() => openMonitor(entry.id)}>
            <SourceDot {...state} /><span id={`${describedBy}-m-${entry.id}`} className="sr-only">{state.label}</span>
            <span>{entry.label}</span><AnomalyCount count={count} />
          </button>
        </li>;
      }
      const { node, label } = entry;
      const state = isReadingLeaf(node) ? readingState(node, activity, liveStatus, now, watchers) : undefined;
      const count = anomalies([node]);
      return <li key={`${entry.kind}:${entry.id}`}>
        <button type="button" className="app-sidebar-item" aria-current={selected?.key === node.key ? "true" : undefined}
          aria-label={`${label}${spoken(count)}`} aria-describedby={state ? `${describedBy}-${entry.id}` : undefined}
          title={[label, catalogueLocation(index, node)].filter(Boolean).join(" — ")} onClick={() => openNode(node)}>
          {state ? <><SourceDot {...state} /><span id={`${describedBy}-${entry.id}`} className="sr-only">{state.label}</span></>
            : <span className="source-dot-space" />}
          <span>{label}</span><AnomalyCount count={count} />
        </button>
      </li>;
    })}
  </Category>;
}
