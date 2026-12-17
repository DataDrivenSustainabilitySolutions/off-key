import { lazy, Suspense, useEffect, useMemo } from "react";
import { ArrowLeft } from "lucide-react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { rememberNavigation } from "@/lib/navigation-draft";
import { MonitoringServiceList } from "../monitoring/MonitoringServiceList";
import { monitoringNavigationKey, resetView } from "@/domain/monitoring/monitoringView";
import { buildMonitoringIndex, readingTargetId, serviceName } from "@/domain/monitoring/serviceModel";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { useEndedMonitors } from "@/domain/monitoring/useEndedMonitors";
import { useCatalogue } from "../workspace/catalogue-context";
import { hasCatalogueSelection } from "../workspace/catalogue-navigation";
import { useDesignTest } from "../dojo/designTest";
import { DesignTestContext } from "../pipelines/designTest";
import { useOpenProposals } from "../pipelines/proposals";
import "../monitoring/monitoring.css";

const ServiceDetail = lazy(() => import("../monitoring/MonitoringServiceDetail"));
const Pipelines = lazy(() => import("../pipelines/PipelineWorkspace"));
const RetainedPipeline = lazy(() => import("../pipelines/PipelineRunView"));

export function ExplorerWorkspace() {
  const { userId, isAuthenticated, isGuest, can } = useAuth();
  // A demo visitor reads the same services a member does, without changing them.
  const canRead = isAuthenticated || isGuest;
  const manageMonitors = can("manage_monitors");
  const designTest = useDesignTest();
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const { system, document, history, favourites: starred, toggleFavourite } = useCatalogue();
  const requestedService = params.get("service");
  const requestedReading = params.get("reading") ?? undefined;
  const requestedStream = requestedReading ? document.readings.find(stream => stream.id === requestedReading) : undefined;
  const initialTarget = params.get("target") ?? (requestedStream && readingTargetId(requestedStream));
  const creating = params.get("create") === "monitoring";
  const monitoring = useMonitoringServices(canRead, requestedService ? 5_000 : 20_000, requestedService ?? params.get("replace") ?? undefined);
  const ended = useEndedMonitors(canRead);
  const pipelineView = !!params.get("pipeline") || ["pipelines", "proposals"].includes(params.get("view") ?? "") || params.has("proposal")
    || creating;
  const legacySourceRedirect = !pipelineView && !requestedService && hasCatalogueSelection(params);
  // Counted where the button shows, so the number is fresh on the way back from a decision.
  const openProposals = useOpenProposals(isAuthenticated && !creating && !pipelineView && !legacySourceRedirect);
  const loadingCreation = creating && !params.get("pipeline") && params.get("view") !== "pipelines" && isAuthenticated
    && (!monitoring.ready || !system.document || system.status === "loading");
  const creationError = monitoring.error || system.error;
  const monitoringIndex = useMemo(() => buildMonitoringIndex(document, system.snapshot?.runtime, [...monitoring.services, ...ended.ended]),
    [document, system.snapshot?.runtime, monitoring.services, ended.ended]);
  const selectedService = monitoring.services.find(service => service.id === requestedService)
    ?? ended.ended.find(service => service.id === requestedService);
  const favourites = useMemo(() => new Set(starred.filter(item => item.kind === "monitor").map(item => item.id)), [starred]);
  // Service detail and setup carry their own breadcrumb and heading.
  const ownHeading = !loadingCreation && (pipelineView || (!!requestedService && !!selectedService));
  let title: string | undefined;
  if (loadingCreation) title = "New monitor";
  else if (pipelineView) {
    title = params.get("pipeline") ? (params.has("activation") ? "Starting monitor" : "Template")
      : params.get("view") === "pipelines" ? "Templates" : params.get("view") === "proposals" ? "Proposals"
        : params.has("replace") ? "Update monitor" : "New monitor";
  } else if (selectedService) title = serviceName(selectedService, monitoringIndex.inputs.get(selectedService.id) ?? []);
  else if (requestedService) title = params.get("tab") === "pipeline" ? "Retained pipeline"
    : monitoring.ready ? "Monitor not found" : "Monitor";
  useDocumentTitle(title, "Monitoring");
  useEffect(() => {
    if (legacySourceRedirect) return;
    rememberNavigation(monitoringNavigationKey(userId), `/${params.size ? `?${params}` : ""}`);
  }, [userId, params, legacySourceRedirect]);

  if (legacySourceRedirect) return <Navigate to={`/sources${location.search}`} replace />;

  const changeView = (view?: Record<string, string | undefined>) => setParams(resetView(params, undefined, view));
  const openService = (id: string) => changeView({ service: id });
  const closeView = () => changeView();
  const createService = () => changeView({ create: "monitoring" });

  const renderView = () => {
    if (loadingCreation) return <p className={creationError ? "ex-banner ex-error" : "ex-muted"} role={creationError ? "alert" : "status"}>
      {creationError || "Opening monitoring setup…"}{creationError && <button onClick={() => void Promise.allSettled([monitoring.reload(), system.refresh()])}>Retry</button>}
    </p>;
    if (pipelineView) return <Suspense fallback={<p className="ex-muted" role="status">Opening pipelines…</p>}>
      <DesignTestContext.Provider value={designTest}><Pipelines services={monitoring.services} index={monitoringIndex} canEdit={manageMonitors}
        initialTarget={initialTarget} initialReading={requestedReading}
        onBack={closeView} onStarted={async id => { await monitoring.reload(); openService(id); }} /></DesignTestContext.Provider></Suspense>;
    if (requestedService && selectedService) return <Suspense fallback={<p className="ex-muted" role="status">Opening monitor…</p>}>
      <ServiceDetail key={selectedService.id} service={selectedService} inputs={monitoringIndex.inputs.get(selectedService.id) ?? []}
        document={document} historyCache={history} canEdit={manageMonitors} favourite={favourites.has(selectedService.id)}
        pipelineState={monitoring.pipelineState ?? undefined} onFavourite={() => toggleFavourite("monitor", selectedService.id)} onRename={name => monitoring.rename(selectedService.id, name)} onBack={closeView}
        onDeleted={async () => { monitoring.remove(selectedService.id); closeView(); await Promise.all([monitoring.reload(), ended.reload()]); }}
        onStopped={() => monitoring.reload()} />
    </Suspense>;
    // A retained run outlives its service row.
    if (requestedService && monitoring.ready && params.get("tab") === "pipeline") return <Suspense fallback={<p role="status">Opening retained run…</p>}><RetainedPipeline key={requestedService} serviceId={requestedService} canEdit={manageMonitors} replaceable={false} /></Suspense>;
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
        {openProposals > 0 && <button className="ex-collection-action" onClick={() => changeView({ view: "proposals" })}>
          Proposals <span className="mn-filter-count">{openProposals}</span>
        </button>}
        {manageMonitors && !creating && !pipelineView && <button className="mn-primary" disabled={system.saving || !system.document || !monitoring.ready} onClick={createService}>
          Create
        </button>}
      </div>
    </div>}
    {system.status === "sign-in-required" && <p className="ex-banner">Sign in to load the catalogue. <Link to="/login">Sign in</Link></p>}
    {system.error && <p className="ex-banner ex-error" role="alert">{system.error}<button onClick={() => void system.refresh()}>Retry</button></p>}
    {renderView()}
  </main>;
}
