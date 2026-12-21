import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Pin } from "lucide-react";
import toast from "react-hot-toast";
import { apiUtils } from "@/lib/api-client";
import { API_CONFIG } from "@/lib/api-config";
import { getErrorMessage } from "@/lib/errors";
import type { ActiveService, JsonValue } from "@/types/monitoring";
import type { EndedMonitorData } from "@/types/pipelines.generated";
import { ActionMenu } from "@/components/ActionMenu";
import { Breadcrumb } from "@/components/Breadcrumb";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { RelativeTime } from "@/components/RelativeTime";
import { formatDateTime } from "@/lib/format-time";
import { InlineName } from "@/components/InlineName";
import { useDetailDocumentTitle } from "@/hooks/use-document-title";
import { MonitoringHistory } from "./MonitoringHistory";
import { chooseTab as withTab } from "@/domain/monitoring/monitoringView";
import type { ReadingHistoryCache } from "@/domain/readings/readingHistoryCache";
import type { SystemDocument } from "@/types/system";
import { modelName, serviceName, strategyName, type MonitoringInput } from "@/domain/monitoring/serviceModel";
import { serviceState } from "@/lib/monitor-state";
import { RationaleCard } from "../workspace/RationaleCard";
import { describeErase } from "@/domain/monitoring/endedMonitor";
import { ShadowReview } from "./ShadowReview";
import { LOCALE } from "@/lib/locale";

type Configuration = {
  monitoring: Record<string, JsonValue>;
  performance_config: Record<string, JsonValue>;
  component_graph?: Record<string, JsonValue>;
};
type Props = { service: ActiveService; inputs: MonitoringInput[]; document: SystemDocument; historyCache?: ReadingHistoryCache; canEdit: boolean; favourite: boolean;
  onFavourite: () => void; onRename: (name: string) => Promise<void>; onBack: () => void; onDeleted: () => Promise<void>; onStopped?: () => void | Promise<void> };
const formatSetting = (value: JsonValue) => typeof value === "number" ? value.toLocaleString(LOCALE) : String(value);
const allTabs = [{ id: "overview", label: "Overview" }, { id: "evidence", label: "Evidence" }, { id: "configuration", label: "Configuration" }];
const endedTabs = allTabs.filter(item => item.id !== "configuration");


export default function MonitoringServiceDetail({ service, inputs, document, historyCache, canEdit, favourite, onFavourite, onRename, onBack, onDeleted, onStopped }: Props) {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const ended = !!service.ended_at;
  const tabs = ended ? endedTabs : allTabs;
  const tab = tabs.some(item => item.id === params.get("tab")) ? params.get("tab")! : "overview";
  const [configuration, setConfiguration] = useState<Configuration>();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [confirm, setConfirm] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [eraseToo, setEraseToo] = useState(false);
  const [erasing, setErasing] = useState<EndedMonitorData | "loading">();
  const state = serviceState(service);
  const name = serviceName(service, inputs);
  const tabLabel = tabs.find(item => item.id === tab)!.label;
  useDetailDocumentTitle(name, tab !== "overview" && tabLabel, "Monitoring");
  const progress = service.operational_status.progress;
  const coverage = service.operational_status.coverage;
  const activity = service.operational_status.activity;
  const inputNames = new Map(inputs.map(input => [input.stream.id, input.stream.label]));
  const describeInputs = (readingIds: string[]) => readingIds.map(id => inputNames.get(id) ?? id).join(", ");
  const removeLabel = service.active ? "Stop and remove monitor" : "Remove monitor";
  useEffect(() => {
    if (ended) return;
    const controller = new AbortController();
    void apiUtils.get<{ configuration?: Configuration }>(API_CONFIG.ENDPOINTS.MONITORING.ITEM(service.id),
      { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) { setConfiguration(result.configuration); setError(""); }
    }, reason => { if (!controller.signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, [service.id, retry, ended]);
  const chooseTab = (next: string, streamId?: string) => setParams(withTab(params, next, streamId));
  const remove = async () => {
    setDeleting(true); setDeleteError("");
    try {
      await apiUtils.delete(`${API_CONFIG.ENDPOINTS.MONITORING.ITEM(service.id)}${eraseToo ? "?erase=true" : ""}`, undefined,
        { timeout: API_CONFIG.MONITORING_LIFECYCLE_TIMEOUT });
      setConfirm(false); await onDeleted();
    } catch (reason) { setDeleteError(getErrorMessage(reason)); }
    finally { setDeleting(false); }
  };
  const askErase = async () => {
    setDeleteError(""); setErasing("loading");
    try { setErasing(await apiUtils.get<EndedMonitorData>(API_CONFIG.ENDPOINTS.MONITORING.DATA(service.id))); }
    catch (reason) { setErasing(undefined); toast.error(`The data to erase could not be counted. ${getErrorMessage(reason)}`); }
  };
  const erase = async () => {
    setDeleting(true); setDeleteError("");
    try {
      await apiUtils.delete(API_CONFIG.ENDPOINTS.MONITORING.DATA(service.id));
      setErasing(undefined); await onDeleted();
    } catch (reason) { setDeleteError(getErrorMessage(reason)); }
    finally { setDeleting(false); }
  };
  const copyId = async () => {
    try { await navigator.clipboard.writeText(service.id); toast.success("Monitor ID copied"); }
    catch { toast.error("The monitor ID could not be copied."); }
  };
  const composerHref = `/designs?monitor=${encodeURIComponent(service.id)}`;
  const takeLiveHref = `${composerHref}&live=1`;
  return <section className="mn-detail" aria-label="Monitor details">
    <Breadcrumb steps={[{ label: "Monitoring", onClick: onBack }]} current={name} />
    <div className="mn-detail-header"><div><h1 aria-label={name}><InlineName value={name} editable={canEdit && !ended} onSave={onRename} ariaLabel="Rename monitor" /></h1>
      <small>{strategyName(service)}{service.model_type ? ` · ${modelName(service.model_type)}` : ""}{service.shadow ? " · Shadow run" : ""}</small></div>
      <div className="mn-detail-actions">{!ended && <button className="mn-favourite ex-icon-button" aria-pressed={favourite} aria-label={favourite ? "Unpin monitor" : "Pin monitor"} onClick={onFavourite}><Pin size={17} /></button>}
        <ActionMenu label="Monitor actions" actions={[{ label: "Copy monitor ID", onSelect: () => void copyId() },
          ...(canEdit ? [{ label: "Ask in chat", onSelect: () => navigate(`/chat?monitor=${encodeURIComponent(service.id)}&label=${encodeURIComponent(name)}`) }] : []),
          ...(canEdit && !ended && configuration?.component_graph ? [{ label: "Open in composer", onSelect: () => navigate(composerHref) }] : []),
          ...(canEdit && ended ? [{ label: "Erase its data", destructive: true, separated: true, onSelect: () => void askErase() }] : []),
          ...(canEdit && !ended ? [{ label: removeLabel, destructive: true, separated: true, onSelect: () => { setDeleteError(""); setEraseToo(false); setConfirm(true); } }] : [])]} />
      </div></div>
    {service.origin && <RationaleCard author={service.origin.author} authorKind={service.origin.author_kind}
      rationale={service.origin.rationale} history={service.origin.history} />}
    <dl className="mn-summary"><div><dt>Status</dt><dd><span className={`mn-state mn-state--${state.tone}`}>{state.label}</span>
      {progress && <>{" · "}{progress.current.toLocaleString(LOCALE)} of {progress.target.toLocaleString(LOCALE)} samples
        <div className="mn-progress" role="progressbar" aria-label="Monitoring preparation" aria-valuemin={0} aria-valuemax={progress.target} aria-valuenow={Math.min(progress.current, progress.target)}>
          <div style={{ width: `${Math.min(100, Math.max(0, progress.current / Math.max(1, progress.target) * 100))}%` }} />
        </div></>}</dd></div>
      <div><dt>Inputs</dt><dd>{service.reading_ids.length} {service.reading_ids.length === 1 ? "reading" : "readings"}</dd></div>
      {ended ? <><div><dt>Started</dt><dd>{formatDateTime(service.created_at ?? "") || "Not recorded"}</dd></div>
        <div><dt>Ended</dt><dd><RelativeTime value={service.ended_at ?? undefined} fallback="Not recorded" /></dd></div></>
        : <><div><dt>Processed</dt><dd>{service.operational_status.processed_message_count.toLocaleString(LOCALE)}</dd></div>
          <div><dt>Last update</dt><dd><RelativeTime value={service.operational_status.updated_at} fallback="Awaiting update" /></dd></div></>}</dl>
    {ended && <p className="ex-muted">This monitor no longer runs. Its results and anomalies are kept until you erase them or retention removes them.</p>}
    <div className="mn-tabs" role="tablist" aria-label="Monitor sections">{tabs.map((item, index) => <button key={item.id} id={`monitor-tab-${item.id}`} role="tab"
      aria-selected={tab === item.id} aria-controls={`monitor-panel-${item.id}`} tabIndex={tab === item.id ? 0 : -1} onClick={() => chooseTab(item.id)} onKeyDown={event => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault(); const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        chooseTab(tabs[next]!.id); window.document.getElementById(`monitor-tab-${tabs[next]!.id}`)?.focus();
      }}>{item.label}</button>)}</div>
    <div className="mn-detail-panel" role="tabpanel" id={`monitor-panel-${tab}`} aria-labelledby={`monitor-tab-${tab}`}>
      {tab === "overview" && <>
        {service.shadow && !ended && <ShadowReview service={service} canEdit={canEdit} onTakeLive={() => navigate(takeLiveHref)} onStopped={onStopped} />}
        {service.operational_status.error && <p className="ex-preview-error" role="alert">{service.operational_status.error}</p>}
        {service.operational_status.detail && <p className="ex-muted">{service.operational_status.detail}</p>}
        {activity && state.category === "attention" && <section className="mn-section"><h3>Monitoring activity</h3>
          <dl className="mn-configuration"><div><dt>Last valid input</dt><dd><RelativeTime value={activity.last_input_at} fallback="Awaiting update" /></dd></div>
            <div><dt>Last inference</dt><dd><RelativeTime value={activity.last_inference_at} fallback="Awaiting update" /></dd></div>
            <div><dt>Last evidence saved</dt><dd><RelativeTime value={activity.last_persisted_at} fallback="Awaiting update" /></dd></div></dl>
          {activity.missing_reading_ids.length > 0 && <p className="ex-muted">Missing inputs: {describeInputs(activity.missing_reading_ids)}</p>}
          {activity.stale_reading_ids.length > 0 && <p className="ex-muted">Stale inputs: {describeInputs(activity.stale_reading_ids)}</p>}
          {Object.keys(activity.stale_after_seconds).length > 0 && <p className="ex-muted">Inputs count as stale after: {Object.entries(activity.stale_after_seconds)
            .map(([id, seconds]) => `${inputNames.get(id) ?? id} ${Math.round(seconds)} s`).join(", ")}.</p>}
        </section>}
        {coverage && (coverage.has_gaps || coverage.dropped_message_count > 0) && <section className="mn-section"><h3>Coverage</h3>
          <p className="ex-muted">Delivery is best effort. Missing observations cannot be replayed.</p>
          <>
            <dl className="mn-configuration"><div><dt>Received observations</dt><dd>{coverage.received_message_count.toLocaleString(LOCALE)}</dd></div>
              <div><dt>Dropped observations</dt><dd>{coverage.dropped_message_count.toLocaleString(LOCALE)}</dd></div>
              <div><dt>Possible interruptions</dt><dd>{coverage.possible_gap_count.toLocaleString(LOCALE)}</dd></div></dl>
            {coverage.has_gaps && <p className="ex-preview-error" role="alert">Monitoring coverage has gaps.
              {coverage.last_gap_at && <> Last gap: <RelativeTime value={coverage.last_gap_at} />.</>}</p>}
            {Object.keys(coverage.dropped_by_reason).length > 0 && <ul>{Object.entries(coverage.dropped_by_reason).map(([reason, count]) =>
              <li key={reason}>{reason.replace(/_/g, " ")}: {count.toLocaleString(LOCALE)}</li>)}</ul>}
          </>
        </section>}
        <section className="mn-section"><h3>Monitored readings</h3><ul className="mn-input-list">
          {inputs.map(input => <li key={input.stream.id}><span>{input.stream.label}<small>{input.path}{input.stream.unit ? ` · ${input.stream.unit}` : ""}</small></span>
            <button onClick={() => chooseTab("evidence", input.stream.id)}>Inspect</button></li>)}
          {!inputs.length && service.reading_ids.map(id => <li key={id}><span>{id}</span></li>)}
        </ul></section>
      </>}
      {tab === "evidence" && (inputs.length ? <MonitoringHistory key={`${service.id}:${params.get("stream") ?? "all"}`}
        service={service} inputs={inputs} connections={document.brokers} historyCache={historyCache}
        initialReading={inputs.some(input => input.stream.id === params.get("stream")) ? params.get("stream")! : undefined} />
        : <p className="ex-muted">These monitor inputs are not available in the current catalogue.</p>)}
      {tab === "configuration" && <>
        {error && <p className="ex-banner ex-error" role="alert">{error}<button onClick={() => setRetry(value => value + 1)}>Retry</button></p>}
        <dl className="mn-configuration"><div><dt>Strategy</dt><dd>{strategyName(service)}</dd></div><div><dt>Model</dt><dd title={service.model_type}>{service.model_type ? modelName(service.model_type) : "Not recorded"}</dd></div>
          {configuration?.monitoring.training_window_size !== undefined && <div><dt>Training samples</dt><dd>{formatSetting(configuration.monitoring.training_window_size)}</dd></div>}
          {configuration?.monitoring.calibration_window_size !== undefined && <div><dt>Calibration samples</dt><dd>{formatSetting(configuration.monitoring.calibration_window_size)}</dd></div>}
        </dl>
        {configuration?.component_graph && <p className="mn-section"><Link className="ex-link" to={composerHref}>Open component graph in composer</Link></p>}
        {configuration && (Object.keys(configuration.monitoring).length > 0 || Boolean(configuration.component_graph)) && <details className="mn-section"><summary>Detector configuration</summary><pre className="mn-json">{JSON.stringify(configuration, null, 2)}</pre></details>}
        <section className="mn-section"><h3>Monitor</h3><dl className="mn-configuration"><div><dt>Created</dt><dd>{formatDateTime(service.created_at ?? "") || "Not recorded"}</dd></div>
          <div><dt>Monitor ID</dt><dd>{service.id}</dd></div></dl></section>
      </>}
    </div>
    <ConfirmDialog open={confirm} title={`${removeLabel}?`} description={<>{name}. {eraseToo
      ? "Its results and anomalies are erased too. This cannot be undone."
      : "Its results and anomalies stay under Ended until you erase them."}
      <label className="mn-erase-choice"><input type="checkbox" checked={eraseToo} disabled={deleting} onChange={event => setEraseToo(event.target.checked)} />
        Also erase its results and anomalies now</label></>}
      confirmLabel={eraseToo ? "Remove and erase" : "Remove monitor"} busyLabel="Removing…" destructive busy={deleting} error={deleteError}
      onConfirm={() => void remove()} onCancel={() => setConfirm(false)} />
    <ConfirmDialog open={erasing !== undefined && erasing !== "loading"} title={`Erase the data of ${name}?`}
      description={erasing && erasing !== "loading" ? describeErase(erasing) : undefined}
      confirmLabel="Erase data" busyLabel="Erasing…" destructive busy={deleting} error={deleteError}
      onConfirm={() => void erase()} onCancel={() => setErasing(undefined)} />
  </section>;
}
