import { lazy, Suspense, useEffect, useMemo } from "react";
import { ArrowLeft } from "lucide-react";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { rememberNavigation } from "@/lib/navigation-draft";
import { MonitoringServiceList } from "../monitoring/MonitoringServiceList";
import { monitoringNavigationKey, resetView } from "@/domain/monitoring/monitoringView";
import { buildMonitoringIndex, serviceName } from "@/domain/monitoring/serviceModel";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { useEndedMonitors } from "@/domain/monitoring/useEndedMonitors";
import { useCatalogue } from "../workspace/catalogue-context";
import { hasCatalogueSelection } from "../workspace/catalogue-navigation";
import "../monitoring/monitoring.css";

const ServiceDetail = lazy(() => import("../monitoring/MonitoringServiceDetail"));

export function ExplorerWorkspace() {
  const { userId, isAuthenticated, isGuest, can } = useAuth();
  // A demo visitor reads the same services a member does, without changing them.
  const canRead = isAuthenticated || isGuest;
  const manageMonitors = can("manage_monitors");
  const location = useLocation();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { system, document, history, favourites: starred, toggleFavourite } = useCatalogue();
  const requestedService = params.get("service");
  const monitoring = useMonitoringServices(canRead, requestedService ? 5_000 : 20_000, requestedService ?? undefined);
  const ended = useEndedMonitors(canRead);
  const legacySourceRedirect = !requestedService && hasCatalogueSelection(params);
  const monitoringIndex = useMemo(() => buildMonitoringIndex(document, system.snapshot?.runtime, [...monitoring.services, ...ended.ended]),
    [document, system.snapshot?.runtime, monitoring.services, ended.ended]);
  const selectedService = monitoring.services.find(service => service.id === requestedService)
    ?? ended.ended.find(service => service.id === requestedService);
  const favourites = useMemo(() => new Set(starred.filter(item => item.kind === "monitor").map(item => item.id)), [starred]);
  const ownHeading = !!requestedService && !!selectedService;
  let title: string | undefined;
  if (selectedService) title = serviceName(selectedService, monitoringIndex.inputs.get(selectedService.id) ?? []);
  else if (requestedService) title = monitoring.ready ? "Monitor not found" : "Monitor";
  useDocumentTitle(title, "Monitoring");
  useEffect(() => {
    if (legacySourceRedirect) return;
    rememberNavigation(monitoringNavigationKey(userId), `/${params.size ? `?${params}` : ""}`);
  }, [userId, params, legacySourceRedirect]);

  if (legacySourceRedirect) return <Navigate to={`/sources${location.search}`} replace />;

  const changeView = (view?: Record<string, string | undefined>) => setParams(resetView(params, undefined, view));
  const openService = (id: string) => changeView({ service: id });
  const closeView = () => changeView();
  const createService = () => navigate("/designs");

  const renderView = () => {
    if (requestedService && selectedService) return <Suspense fallback={<p className="ex-muted" role="status">Opening monitor…</p>}>
      <ServiceDetail key={selectedService.id} service={selectedService} inputs={monitoringIndex.inputs.get(selectedService.id) ?? []}
        document={document} historyCache={history} canEdit={manageMonitors} favourite={favourites.has(selectedService.id)}
        onFavourite={() => toggleFavourite("monitor", selectedService.id)} onRename={name => monitoring.rename(selectedService.id, name)} onBack={closeView}
        onDeleted={async () => { monitoring.remove(selectedService.id); closeView(); await Promise.all([monitoring.reload(), ended.reload()]); }}
        onStopped={() => monitoring.reload()} />
    </Suspense>;
    if (requestedService) return <div className="mn-empty"><p>{monitoring.error || (!monitoring.ready ? "Loading monitor…" : "Service not found.")}</p>
      <button onClick={closeView}><ArrowLeft size={14} aria-hidden="true" />All monitors</button>{monitoring.error && <button onClick={() => void monitoring.reload()}>Retry</button>}
    </div>;
    return canRead && <MonitoringServiceList draftKey={`monitoring:${userId}:services`} services={monitoring.services}
      ended={ended.ended} index={monitoringIndex} ready={monitoring.ready} error={monitoring.error || ended.error} favourites={favourites}
      serviceHref={id => `/?service=${encodeURIComponent(id)}`}
      onFavourite={id => toggleFavourite("monitor", id)} onOpen={openService} onRetry={() => void Promise.all([monitoring.reload(), ended.reload()])} />;
  };

  return <main className="ex-main-content" aria-label="Monitoring workspace">
    {!ownHeading && <div className="ex-workspace-heading">
      <div><h1>Monitoring</h1>
        <p className="app-page-subtitle">Monitors watch your readings and flag what looks unusual.</p></div>
      <div className="ex-workspace-actions">
        {manageMonitors && <button className="mn-primary" disabled={system.saving || !system.document || !monitoring.ready} onClick={createService}>
          Create
        </button>}
      </div>
    </div>}
    {system.status === "sign-in-required" && <p className="ex-banner">Sign in to load the catalogue. <Link to="/login">Sign in</Link></p>}
    {system.error && <p className="ex-banner ex-error" role="alert">{system.error}<button onClick={() => void system.refresh()}>Retry</button></p>}
    {renderView()}
  </main>;
}
