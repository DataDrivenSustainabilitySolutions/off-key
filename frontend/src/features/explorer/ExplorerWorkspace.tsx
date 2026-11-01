import { lazy, Suspense, useEffect, useMemo } from "react";
import { ArrowLeft } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { rememberNavigation } from "@/lib/navigation-draft";
import { SystemLiveControls } from "../catalogue/SystemLiveControls";
import { collectionApplied } from "@/domain/system/collectionRules";
import { MonitoringServiceList } from "../monitoring/MonitoringServiceList";
import { monitoringNavigationKey, resetView } from "@/domain/monitoring/monitoringView";
import { buildMonitoringIndex, readingTargetId, serviceName, servicesForScope } from "@/domain/monitoring/serviceModel";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { useEndedMonitors } from "@/domain/monitoring/useEndedMonitors";
import { useCatalogue } from "../workspace/catalogue-context";
import { WorkspaceBack } from "../workspace/WorkspaceBack";
import { useReadingState } from "../workspace/use-reading-state";
import { CopyToDojo } from "../dojo/CopyToDojo";
import { useDesignTest } from "../dojo/designTest";
import { DesignTestContext } from "../pipelines/designTest";
import { useOpenProposals } from "../pipelines/proposals";
import { catalogueSelectionLabel, missingSelectionMessage, withCatalogueSource } from "../workspace/catalogue-navigation";
import "../monitoring/monitoring.css";

const Preview = lazy(() => import("../readings/ExplorerPreview"));
const ServiceDetail = lazy(() => import("../monitoring/MonitoringServiceDetail"));
const ServiceCreate = lazy(() => import("../monitoring/MonitoringServiceCreate").then(module => ({ default: module.MonitoringServiceCreate })));
const Pipelines = lazy(() => import("../pipelines/PipelineWorkspace"));
const RetainedPipeline = lazy(() => import("../pipelines/PipelineRunView"));

export function ExplorerWorkspace() {
  const { userId, isAuthenticated, isGuest, can } = useAuth();
  // A demo visitor reads the same services a member does, without changing them.
  const canRead = isAuthenticated || isGuest;
  const manageMonitors = can("manage_monitors");
  const designTest = useDesignTest();
  const [params, setParams] = useSearchParams();
  const { system, document, index, selected, selectionMissing, streamIds, liveStreamIds, telemetry, history,
    favourites: starred, toggleFavourite, openEditor } = useCatalogue();
  const readingState = useReadingState(selected);
  const requestedService = params.get("service");
  const requestedReading = params.get("reading") ?? undefined;
  const requestedStream = requestedReading ? document.readings.find(stream => stream.id === requestedReading) : undefined;
  const initialTarget = params.get("target") ?? (requestedStream && readingTargetId(requestedStream));
  const creating = params.get("create") === "monitoring";
  const monitoring = useMonitoringServices(canRead, requestedService ? 5_000 : 20_000, requestedService ?? params.get("replace") ?? undefined);
  const ended = useEndedMonitors(canRead);
  const pipelineView = !!params.get("pipeline") || ["pipelines", "proposals"].includes(params.get("view") ?? "") || params.has("proposal")
    || creating && monitoring.authoringEnabled;
  // Counted where the button shows, so the number is fresh on the way back from a decision.
  const openProposals = useOpenProposals(isAuthenticated && !creating && !pipelineView);
  const loadingCreation = creating && !params.get("pipeline") && params.get("view") !== "pipelines" && isAuthenticated
    && (!monitoring.ready || !system.document || system.status === "loading");
  const creationError = monitoring.error || system.error;
  const monitoringIndex = useMemo(() => buildMonitoringIndex(document, system.snapshot?.runtime, [...monitoring.services, ...ended.ended]),
    [document, system.snapshot?.runtime, monitoring.services, ended.ended]);
  const scopedServices = useMemo(() => servicesForScope(monitoring.services, monitoringIndex, streamIds),
    [monitoring.services, monitoringIndex, streamIds]);
  const scopedEnded = useMemo(() => servicesForScope(ended.ended, monitoringIndex, streamIds), [ended.ended, monitoringIndex, streamIds]);
  const selectedService = monitoring.services.find(service => service.id === requestedService)
    ?? ended.ended.find(service => service.id === requestedService);
  const favourites = useMemo(() => new Set(starred.filter(item => item.kind === "monitor").map(item => item.id)), [starred]);
  // A selected source shows the same header as on Sources; the services that use it follow.
  const preview = !!selected;
  const previewReadings = useMemo(() => {
    const ids = new Set(streamIds ?? []);
    return document.readings.filter(stream => ids.has(stream.id));
  }, [document.readings, streamIds]);
  // Service detail and setup carry their own breadcrumb and heading.
  const ownHeading = !loadingCreation && !(selectionMissing && !pipelineView)
    && (pipelineView || creating && manageMonitors || !!requestedService && !!selectedService);
  const selectedLabel = selected && (selected.entityKind === "stream"
    ? document.readings.find(stream => stream.id === selected.objectId)?.label ?? selected.label : selected.label);
  let title = catalogueSelectionLabel(document, selected);
  if (loadingCreation) title = "New monitor";
  else if (selectionMissing && !pipelineView) title = "Source not found";
  else if (pipelineView) {
    title = params.get("pipeline") ? (params.has("activation") ? "Starting monitor" : "Template")
      : params.get("view") === "pipelines" ? "Templates" : params.get("view") === "proposals" ? "Proposals"
        : params.has("replace") ? "Update monitor" : "New monitor";
  } else if (creating) title = "New monitor";
  else if (selectedService) title = serviceName(selectedService, monitoringIndex.inputs.get(selectedService.id) ?? []);
  else if (requestedService) title = params.get("tab") === "pipeline" ? "Retained pipeline"
    : monitoring.ready ? "Monitor not found" : "Monitor";
  useDocumentTitle(title, "Monitoring");
  useEffect(() => {
    rememberNavigation(monitoringNavigationKey(userId), `/${params.size ? `?${params}` : ""}`);
  }, [userId, params]);

  const changeView = (view?: Record<string, string | undefined>) => setParams(resetView(params, selected?.key, view));
  const openService = (id: string) => changeView({ service: id });
  const closeView = () => changeView();
  const createService = () => {
    const inputs = streamIds ?? [];
    const chosen = new Set(inputs);
    const targets = [...new Set(document.readings.filter(stream => chosen.has(stream.id)).map(readingTargetId))];
    changeView({ create: "monitoring", ...(selected?.entityKind === "stream" ? { reading: selected.objectId }
      : inputs.length === 1 ? { reading: inputs[0] } : targets.length === 1 ? { target: targets[0] } : {}) });
  };
  const rename = async (kind: Parameters<typeof system.rename>[0], id: string, name: string) => {
    if (!await system.rename(kind, id, name)) throw new Error("The name could not be saved.");
  };

  const renderView = () => {
    if (loadingCreation) return <p className={creationError ? "ex-banner ex-error" : "ex-muted"} role={creationError ? "alert" : "status"}>
      {creationError || "Opening monitoring setup…"}{creationError && <button onClick={() => void Promise.allSettled([monitoring.reload(), system.refresh()])}>Retry</button>}
    </p>;
    if (selectionMissing && !pipelineView) return <p role="alert">{missingSelectionMessage(params)}</p>;
    if (pipelineView) return <Suspense fallback={<p className="ex-muted" role="status">Opening pipelines…</p>}>
      <DesignTestContext.Provider value={designTest}><Pipelines services={monitoring.services} index={monitoringIndex} canEdit={manageMonitors}
        initialTarget={initialTarget} initialReading={requestedReading}
        onBack={closeView} onStarted={async id => { await monitoring.reload(); openService(id); }} /></DesignTestContext.Provider></Suspense>;
    if (creating) return <Suspense fallback={<p className="ex-muted" role="status">Opening setup…</p>}>
      {manageMonitors ? <ServiceCreate key={`${initialTarget ?? ""}:${requestedReading ?? ""}`}
        targets={monitoringIndex.targets} services={monitoring.services}
        initialTarget={initialTarget}
        initialReading={requestedReading} byStream={monitoringIndex.byStream}
        collectionReady={collectionApplied(system.snapshot?.runtime)} document={document}
        draftKey={`service-setup:${userId}:${params.get("target") ?? ""}:${requestedReading ?? ""}`}
        onStarted={async id => { await monitoring.reload(); if (id) openService(id); else closeView(); }} onBack={closeView} />
        : <p className="ex-muted">{system.status === "loading" ? "Loading…" : "Creating monitors needs the Manage monitors permission."}</p>}
    </Suspense>;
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
    const services = canRead && <MonitoringServiceList draftKey={`monitoring:${userId}:services`} services={scopedServices}
      ended={scopedEnded} index={monitoringIndex} ready={monitoring.ready} error={monitoring.error || ended.error} favourites={favourites}
      serviceHref={id => withCatalogueSource(`/?service=${encodeURIComponent(id)}`, selected)}
      onFavourite={id => toggleFavourite("monitor", id)} onOpen={openService} onRetry={() => void Promise.all([monitoring.reload(), ended.reload()])} />;
    if (!preview) return services;
    return <Suspense fallback={<p className="ex-muted" role="status">Opening source…</p>}><Preview key={selected.key} node={{ ...selected, streamIds: streamIds ?? [] }}
        index={index} document={document} telemetry={telemetry} historyCache={history} canEdit={system.canEdit} saving={system.saving}
        error={system.error} onRename={rename} onEdit={openEditor}
        runtime={system.snapshot?.runtime} favourite={starred.some(item => item.kind === "reading" && item.id === selected.objectId)}
        onFavourite={id => toggleFavourite("reading", id)} readingState={readingState}
        actions={<CopyToDojo compact scope={selectedLabel ?? selected.label} readings={previewReadings} />}>
        {services}
      </Preview>
    </Suspense>;
  };

  return <main className="ex-main-content" aria-label="Monitoring workspace">
    {!ownHeading && <><div className="ex-workspace-heading">
      {/* A selected source carries the page title, as on Sources; the heading row keeps only the way back. */}
      {(selected || selectionMissing) && !creating && !requestedService ? <WorkspaceBack label="Monitoring" /> : <div><h1>Monitoring</h1>
        <p className="app-page-subtitle">Monitors watch your readings and flag what looks unusual.</p></div>}
      <div className="ex-workspace-actions">
        {selected && !creating && !requestedService && liveStreamIds.length > 0 && <SystemLiveControls telemetry={telemetry}
          canStart={system.canEdit} canView={!!system.snapshot} disabled={system.saving} preview />}
        {openProposals > 0 && <button className="ex-collection-action" onClick={() => changeView({ view: "proposals" })}>
          Proposals <span className="mn-filter-count">{openProposals}</span>
        </button>}
        {manageMonitors && !creating && !pipelineView && <button className="mn-primary" disabled={system.saving || !system.document || !monitoring.ready} onClick={createService}>
          Create
        </button>}
      </div>
    </div>
    </>}
    {system.status === "sign-in-required" && <p className="ex-banner">Sign in to load the catalogue. <Link to="/login">Sign in</Link></p>}
    {system.error && <p className="ex-banner ex-error" role="alert">{system.error}<button onClick={() => void system.refresh()}>Retry</button></p>}
    {renderView()}
  </main>;
}
