import { lazy, Suspense, useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SystemLiveControls } from "./SystemLiveControls";
import { scopeForNode, safeServiceReturn, policyLabel, recordingScopeReadingIds } from "@/domain/system/collectionRules";
import { readingTargetId } from "@/domain/monitoring/serviceModel";
import { useRecording } from "./useRecording";
import { SourceRecordingInspector } from "./SourceRecordingInspector";
import { PushTokensSection } from "./PushTokensSection";
import { SourceDiscoveryDialog } from "./SourceDiscoveryDialog";
import { POLL_SECONDS, startRecording, stopRecording } from "./recordingEdits";
import { BrokerCheckMark } from "./BrokerCheck";
import { checkProblem, checkTone, outcomes, useBrokerChecks } from "./useBrokerChecks";
import { useCatalogue } from "../workspace/catalogue-context";
import type { CatalogueRow } from "../workspace/catalogue-tree";
import type { RootRowParts } from "../workspace/ExplorerList";
import { WorkspaceCatalogue } from "../workspace/WorkspaceCatalogue";
import { WorkspaceBack } from "../workspace/WorkspaceBack";
import { CHAT_READINGS, NEW_CHAT_HREF } from "../workspace/application-navigation";
import { useReadingState } from "../workspace/use-reading-state";
import { brokerRecording } from "@/domain/system/sourceState";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { catalogueSelectionLabel, missingSelectionMessage, type SourceTab } from "../workspace/catalogue-navigation";
import { systemApi } from "@/domain/system/systemApi";
import type { ExplorerNode } from "@/domain/system/navigationIndex";
import type { SystemConnection, SystemDocument, SystemRuntime, SystemStream } from "@/types/system";
import "./sources.css";

const Preview = lazy(() => import("../readings/ExplorerPreview"));

type Tone = "positive" | "warning" | "danger" | "neutral";
/** What a broker row says about recording; a live preview never counts as recording. */
function brokerStatus(source: { state: string; message?: string | null } | undefined, enabled: number,
  protocol?: SystemConnection["protocol"], check?: string): { label: string; tone: Tone; reason?: string } {
  const label = brokerRecording(source, enabled, protocol);
  const tone: Tone = label === "Recording" ? "positive" : label === "Unreachable" ? "danger" : label === "Not recorded" ? "neutral" : "warning";
  return { label, tone, reason: label === "Unreachable" ? source?.message ?? undefined : label === "Not recorded" ? check : undefined };
}
/** A recorded broker that is retrying or gave up can be retried now. */
const canRetry = (state?: string) => state === "error" || state === "reconnecting";

const enabledReadings = (document: SystemDocument, runtime: SystemRuntime | undefined, id: string) =>
  document.readings.filter(stream => stream.broker_id === id && (runtime?.bindings?.[stream.id]?.policy.mode ?? "off") !== "off").length;

/** Header actions for the selected source, given by the page so that this tab stays free of other tabs. */
export type SourceActions = (scope: string, readings: SystemStream[]) => ReactNode;
export type SourcePanelContext = { node: ExplorerNode; streamIds: string[]; readings: SystemStream[]; label: string };

export function SourcesWorkspace({
  sourceActions,
  monitoringPanel,
  anomaliesPanel,
}: {
  sourceActions?: SourceActions;
  monitoringPanel?: (context: SourcePanelContext) => ReactNode;
  anomaliesPanel?: (context: SourcePanelContext) => ReactNode;
} = {}) {
  const { can } = useAuth();
  const manageMonitors = can("manage_monitors");
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { system, document, index, selected, selectionMissing, streamIds, liveStreamIds, telemetry, history,
    openEditor, selectSource, favourites, toggleFavourite } = useCatalogue();
  const readingState = useReadingState(selected);
  const runtime = system.snapshot?.runtime;
  const scope = useMemo(() => scopeForNode(selected), [selected]);
  // MQTT topic policies apply across the whole broker, even when reached through an entity.
  const ids = useMemo(() => scope && selected ? recordingScopeReadingIds(document, selected) : streamIds ?? [], [document, scope, selected, streamIds]);
  const recording = useRecording(system.snapshot, system.applyRules);
  const protocolOf = (id: string) => document.brokers.find(item => item.id === id)?.protocol;
  const isPolled = (id: string) => protocolOf(id) === "http";
  const isPush = (id: string) => protocolOf(id) === "push";
  const brokerChecks = useBrokerChecks();
  const sources = runtime?.ingress?.sources;
  // A recorded broker already reports its state; push sources have no pull connection to probe.
  const idleBrokers = document.brokers
    .filter(item => item.protocol !== "push" && [undefined, "error"].includes(sources?.[item.id]?.state))
    .map(item => item.id);
  const selectedBroker = selected?.kind === "connection" ? selected.connectionId : undefined;
  const selectedConnection = selectedBroker ? document.brokers.find(item => item.id === selectedBroker) : undefined;
  const selectedIsPush = selectedConnection?.protocol === "push";
  const selectedState = selectedBroker ? sources?.[selectedBroker]?.state : undefined;
  const [discovering, setDiscovering] = useState(false);
  const [reconnects, setReconnects] = useState<Record<string, { pending: boolean; error?: string }>>({});
  const retryBroker = async (id: string) => {
    setReconnects(current => ({ ...current, [id]: { pending: true } }));
    try {
      await systemApi.reconnectConnection(id);
      await system.refreshRuntime();
      setReconnects(current => ({ ...current, [id]: { pending: false } }));
    } catch (error) {
      setReconnects(current => ({ ...current, [id]: { pending: false,
        error: error instanceof Error && error.message ? error.message : "The broker could not be reconnected." } }));
    }
  };
  /** Each broker row offers what fits its state: Record, Stop, or Reconnect and Stop. */
  const rowActions = (id: string, label: string) => {
    if (!system.canEdit) return null;
    const state = sources?.[id]?.state;
    const busy = recording.saving === id;
    const recorded = !!state || enabledReadings(document, runtime, id) > 0;
    const stop = <Button variant={canRetry(state) ? "ghost" : "outline"} size="sm"
      className={canRetry(state) ? "source-broker-stop-ghost" : "source-broker-stop"} disabled={busy}
      title="Stop recording this broker. Stored history is kept." aria-label={`Stop recording ${label}`}
      onClick={() => void recording.save(stopRecording(id, runtime))}>{busy ? "Stopping…" : "Stop"}</Button>;
    if (canRetry(state)) {
      const pending = !!reconnects[id]?.pending;
      return <><Button variant="outline" size="sm" disabled={pending} title="Retry the recording connection to this broker now"
        aria-label={`Reconnect recording for ${label}`} onClick={() => void retryBroker(id)}>
        {pending ? "Reconnecting…" : "Reconnect"}</Button>{stop}</>;
    }
    if (recorded) return stop;
    const polled = isPolled(id);
    const push = isPush(id);
    return <Button variant="outline" size="sm" disabled={busy} title={polled
      ? `Ask this API every ${POLL_SECONDS} seconds and record its readings, also while you are signed out`
      : push
        ? "Accept and record pushed batches for this source's readings"
        : "Record every message from this broker, also while you are signed out"}
      aria-label={`Record ${label}`} onClick={() => void recording.save(startRecording(id, polled))}>
      {busy ? "Starting…" : "Record"}</Button>;
  };
  const safeReturn = safeServiceReturn(params.get("returnTo"));
  const selectedLabel = catalogueSelectionLabel(document, selected);
  const favouriteItem = !!selected && favourites.some(item =>
    (selected.entityKind === "device" ? item.kind === "device" : item.kind === "reading") && item.id === selected.objectId);
  const previewReadings = useMemo(() => {
    const chosen = new Set(streamIds ?? []);
    return document.readings.filter(stream => chosen.has(stream.id));
  }, [document.readings, streamIds]);
  useDocumentTitle(selectionMissing ? "Source not found" : selectedLabel, "Sources");

  const tabs = useMemo((): { id: SourceTab; label: string }[] => [
    ...(monitoringPanel ? [{ id: "monitoring" as const, label: "Monitoring" }] : []),
    { id: "recording" as const, label: "Recording" },
    ...(anomaliesPanel ? [{ id: "anomalies" as const, label: "Anomalies" }] : []),
  ], [monitoringPanel, anomaliesPanel]);
  const defaultTab = tabs[0]!.id;
  const requestedTab = params.get("tab");
  const activeTab: SourceTab = tabs.some(item => item.id === requestedTab) ? requestedTab as SourceTab : defaultTab;
  const chooseTab = (next: SourceTab) => setParams(previous => {
    const updated = new URLSearchParams(previous);
    if (next === defaultTab) updated.delete("tab"); else updated.set("tab", next);
    return updated;
  }, { replace: true });

  const askAbout = () => {
    const query = new URLSearchParams();
    for (const id of (streamIds ?? []).slice(0, CHAT_READINGS)) query.append("reading", id);
    navigate(`${NEW_CHAT_HREF}?${query}`);
  };
  const createMonitor = () => {
    const inputs = streamIds ?? [];
    const chosen = new Set(inputs);
    const targets = [...new Set(document.readings.filter(stream => chosen.has(stream.id)).map(readingTargetId))];
    const query = new URLSearchParams();
    if (selected?.entityKind === "stream" && selected.objectId) query.set("reading", selected.objectId);
    else if (inputs.length === 1 && inputs[0]) query.set("reading", inputs[0]);
    else if (targets.length === 1 && targets[0]) query.set("target", targets[0]);
    const suffix = query.toString();
    navigate(`/designs${suffix ? `?${suffix}` : ""}`);
  };

  const rename = async (kind: Parameters<typeof system.rename>[0], id: string, label: string) => {
    if (!await system.rename(kind, id, label)) throw new Error("The name was not saved.");
  };
  const readingLinks = <section className="workspace-entity-readings" aria-label="Device readings">
    <h3>Readings</h3><p className="ex-muted">Select a reading to change how it is recorded.</p>
    {ids.length ? ids.flatMap(id => {
      const stream = document.readings.find(item => item.id === id);
      const node = index.nodes.get(index.objectKeys.get(id)?.[0] ?? "");
      return stream && node ? <button key={id} className="source-broker" onClick={() => selectSource(node, { tab: "recording" })}>
        <strong>{stream.label}</strong><span>{stream.topic}</span><span>{policyLabel(runtime?.bindings?.[id]?.policy)}</span>
      </button> : [];
    }) : <p className="ex-muted">No readings registered for this device.</p>}
  </section>;
  const configuration = scope ? <>
    {scope.kind === "topic" && <p className="ex-muted">A {isPolled(scope.broker_id) ? "path" : isPush(scope.broker_id) ? "metric" : "topic"} setting applies to all matching readings on this broker.</p>}
    <SourceRecordingInspector key={JSON.stringify(scope)} scope={scope} ids={ids} document={document}
      runtime={runtime} canEdit={system.canEdit} recording={recording} />
    {selectedBroker && selectedIsPush && <PushTokensSection key={selectedBroker} connectionId={selectedBroker} canEdit={system.canEdit} />}
  </> : readingLinks;

  const panelContext = selected ? { node: selected, streamIds: streamIds ?? [], readings: previewReadings, label: selectedLabel ?? selected.label } : undefined;
  const sourceContent = !panelContext ? null : tabs.length === 1 ? configuration : <>
    <div className="source-tabs" role="tablist" aria-label="Source sections">
      {tabs.map((item, position) => <button key={item.id} id={`source-tab-${item.id}`} type="button" role="tab"
        aria-selected={activeTab === item.id} aria-controls={`source-panel-${item.id}`} tabIndex={activeTab === item.id ? 0 : -1}
        onClick={() => chooseTab(item.id)} onKeyDown={event => {
          if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
          event.preventDefault();
          const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
            : (position + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
          chooseTab(tabs[next]!.id);
          window.document.getElementById(`source-tab-${tabs[next]!.id}`)?.focus();
        }}>{item.label}</button>)}
    </div>
    <div className="source-tab-panel" role="tabpanel" id={`source-panel-${activeTab}`} aria-labelledby={`source-tab-${activeTab}`}>
      {activeTab === "monitoring" && monitoringPanel?.(panelContext)}
      {activeTab === "recording" && configuration}
      {activeTab === "anomalies" && anomaliesPanel?.(panelContext)}
    </div>
  </>;

  /** A broker in the catalogue shows its connection check, how many readings it records and what can be done to it. */
  const brokerRow = (row: CatalogueRow): RootRowParts | undefined => {
    const item = row.node.kind === "connection" ? document.brokers.find(broker => broker.id === row.node.connectionId) : undefined;
    if (!item) return undefined;
    const readings = document.readings.filter(stream => stream.broker_id === item.id).length;
    const enabled = enabledReadings(document, runtime, item.id);
    const source = sources?.[item.id];
    const check = brokerChecks.checks[item.id];
    const status = brokerStatus(source, enabled, item.protocol, source ? undefined : checkProblem(check));
    const reason = status.reason ?? reconnects[item.id]?.error;
    const checkLabel = check && !check.pending
      ? (check.result ? outcomes[check.result.status] : "Check failed")
      : undefined;
    const statusLabel = reason && status.tone === "neutral" ? (checkLabel ?? "Unreachable") : status.label;
    const problemTone = source || !check ? "danger" : checkTone(check) === "warning" ? "warning" : "danger";
    return {
      mark: <BrokerCheckMark statusLabel={statusLabel} statusTone={status.tone} check={check} problem={reason} problemTone={problemTone} />,
      meta: readings > 0 ? `${enabled}/${readings} ${readings === 1 ? "reading" : "readings"}` : "0 readings",
      actions: rowActions(item.id, item.label) ?? undefined,
      tone: status.tone,
    };
  };

  const overviewPending = !selected && recording.pending;
  const reconnectError = selectedBroker ? reconnects[selectedBroker]?.error : undefined;
  return <main className={`ex-main-content${selected || selectionMissing ? "" : " source-page-overview"}`} aria-label="Sources workspace">
    {/* A selected source's preview carries the page title; the heading row keeps only the way back. */}
    <div className="ex-workspace-heading">{selected || selectionMissing
      ? <WorkspaceBack label="Sources" />
      : <div><h1>Sources</h1>
        <p className="app-page-subtitle">Brokers and APIs that send readings, and whether each one is recorded.</p></div>}<div className="ex-workspace-actions">
      {safeReturn !== "/" && <Link to={safeReturn}>Return to monitor setup</Link>}
      {selectedConnection && selectedConnection.protocol !== "push" && system.canEdit && <Button variant="outline" size="sm"
        disabled={system.saving} title="Inspect live messages or endpoints and add discovered readings"
        onClick={() => setDiscovering(true)}>Discover readings</Button>}
      {selectedBroker && system.canEdit && canRetry(selectedState) && <Button variant="outline" size="sm"
        disabled={!!reconnects[selectedBroker]?.pending} title="Retry the recording connection to this broker now"
        onClick={() => void retryBroker(selectedBroker)}>{reconnects[selectedBroker]?.pending ? "Reconnecting…" : "Reconnect recording"}</Button>}
      {selected && !selectedIsPush && liveStreamIds.length > 0 && <SystemLiveControls telemetry={telemetry} canStart={system.canEdit} canView={!!system.snapshot}
        disabled={system.saving} preview />}
      {selected && manageMonitors && (streamIds?.length ?? 0) > 0 && <Button variant="outline" size="sm"
        title="Open a chat with an agent about these readings" onClick={askAbout}>Ask about this</Button>}
      {selected && manageMonitors && <Button size="sm" disabled={system.saving || !system.document} onClick={createMonitor}>Create monitor</Button>}
      {system.canEdit && !selected && idleBrokers.length > 0 && <Button variant="outline" disabled={brokerChecks.running}
        title="Connect once to each broker that is not recorded, then disconnect" onClick={() => void brokerChecks.checkAll(idleBrokers)}>
        {brokerChecks.running ? "Checking…" : "Check connections"}</Button>}
      {system.canEdit && !selected && <DropdownMenu><DropdownMenuTrigger asChild><Button>Add</Button></DropdownMenuTrigger>
        <DropdownMenuContent align="end" sideOffset={6} className="app-popover">
          <DropdownMenuItem className="app-menu-item" onSelect={() => openEditor("connection")}>Broker</DropdownMenuItem>
          <DropdownMenuItem className="app-menu-item" onSelect={() => openEditor("device")}>Device</DropdownMenuItem>
          <DropdownMenuItem className="app-menu-item" disabled={!document.brokers.length} onSelect={() => openEditor("stream")}>Reading</DropdownMenuItem>
          <DropdownMenuItem className="app-menu-item" onSelect={() => openEditor("group")}>Collection</DropdownMenuItem>
        </DropdownMenuContent></DropdownMenu>}
    </div></div>
    {reconnectError && <p role="alert" className="ex-banner ex-error">{reconnectError}</p>}
    {system.error && <p role="alert" className="ex-banner ex-error">{system.error}<button onClick={() => void system.refreshRuntime()}>Retry</button></p>}
    {!selected && recording.problem && <p role="alert" className="ex-banner ex-error">{recording.problem}</p>}
    {overviewPending && <div className="source-confirm" role="alert">
      <p>This stops {recording.pending!.monitors.length === 1 ? "1 running monitor" : `${recording.pending!.monitors.length} running monitors`} that
        {recording.pending!.monitors.length === 1 ? " uses" : " use"} these readings. Their settings are kept.</p>
      <div className="ex-collection-actions"><Button size="sm" onClick={recording.confirm}>Stop monitors and save</Button>
        <Button size="sm" variant="ghost" onClick={recording.cancel}>Cancel</Button></div>
    </div>}
    {selectionMissing ? <p role="alert">{missingSelectionMessage(params)}</p> : selected ? <Suspense fallback={<p role="status">Opening source…</p>}>
      <Preview key={selected.key} node={{ ...selected, streamIds: ids }} index={index} document={document} telemetry={telemetry} historyCache={history}
        canEdit={system.canEdit} saving={system.saving} error={system.error} onRename={rename} onEdit={openEditor}
        runtime={runtime} favourite={favouriteItem} onFavourite={(kind, id) => toggleFavourite(kind, id)} readingState={readingState}
        actions={sourceActions?.(selectedLabel ?? selected.label, previewReadings)}
        connectionCheck={selectedBroker && !selectedState ? checkProblem(brokerChecks.checks[selectedBroker]) : undefined}>
        {sourceContent}
      </Preview>
    </Suspense> : <section aria-label="Broker overview" className="source-overview">
      <WorkspaceCatalogue rootRow={brokerRow} />
    </section>}
    {selectedConnection && selectedConnection.protocol !== "push" && (
      <SourceDiscoveryDialog
        key={selectedConnection.id}
        open={discovering}
        connection={selectedConnection}
        document={document}
        revision={system.revision ?? 0}
        onSave={system.save}
        onClose={() => setDiscovering(false)}
      />
    )}
  </main>;
}
