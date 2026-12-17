import { useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { buildMonitoringIndex, servicesForScope } from "@/domain/monitoring/serviceModel";
import { useEndedMonitors } from "@/domain/monitoring/useEndedMonitors";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { useCatalogue } from "../workspace/catalogue-context";
import { MonitoringServiceList } from "./MonitoringServiceList";
import "./monitoring.css";

/** Monitors watching the selected catalogue source, shown on the Source page's Monitoring tab. */
export function SourceMonitoringPanel({ streamIds }: { streamIds: string[] }) {
  const { userId, isAuthenticated, isGuest } = useAuth();
  const canRead = isAuthenticated || isGuest;
  const navigate = useNavigate();
  const { system, document, favourites: starred, toggleFavourite } = useCatalogue();
  const monitoring = useMonitoringServices(canRead, 20_000);
  const ended = useEndedMonitors(canRead);
  const monitoringIndex = useMemo(() => buildMonitoringIndex(document, system.snapshot?.runtime, [...monitoring.services, ...ended.ended]),
    [document, system.snapshot?.runtime, monitoring.services, ended.ended]);
  const scopedServices = useMemo(() => servicesForScope(monitoring.services, monitoringIndex, streamIds),
    [monitoring.services, monitoringIndex, streamIds]);
  const scopedEnded = useMemo(() => servicesForScope(ended.ended, monitoringIndex, streamIds),
    [ended.ended, monitoringIndex, streamIds]);
  const favourites = useMemo(() => new Set(starred.filter(item => item.kind === "monitor").map(item => item.id)), [starred]);
  if (!canRead) return null;
  return <MonitoringServiceList draftKey={`source-monitoring:${userId}`} services={scopedServices} ended={scopedEnded}
    index={monitoringIndex} ready={monitoring.ready} error={monitoring.error || ended.error} favourites={favourites}
    serviceHref={id => `/?service=${encodeURIComponent(id)}`}
    onFavourite={id => toggleFavourite("monitor", id)}
    onOpen={id => navigate(`/?service=${encodeURIComponent(id)}`)}
    onRetry={() => void Promise.all([monitoring.reload(), ended.reload()])} />;
}
