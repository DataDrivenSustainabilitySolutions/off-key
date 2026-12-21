import { useCallback, useMemo, useState, type KeyboardEvent } from "react";
import { serviceState } from "@/lib/monitor-state";
import { Minus, Plus, RotateCcw } from "lucide-react";
import { EChart } from "@/features/charts/EChart";
import { TelemetryDetectorControls } from "@/features/charts/TelemetryDetectorControls";
import { useChartColors } from "@/features/charts/use-chart-colors";
import { useDetectorSelection } from "@/features/charts/use-detector-selection";
import { useNavigationDraft } from "@/lib/navigation-draft";
import { buildMonitoringChartOption, formatChartTime } from "@/features/charts/telemetry-chart";
import { alarmText } from "@/features/charts/telemetry-detectors";
import { getChartDomain } from "@/features/charts/telemetry-thresholds";
import type { ActiveService } from "@/types/monitoring";
import { isScoring } from "@/lib/monitoring-services";
import type { SystemConnection } from "@/types/system";
import type { ReadingHistoryCache } from "@/domain/readings/readingHistoryCache";
import type { MonitoringInput } from "@/domain/monitoring/serviceModel";
import { buildServiceHistoryModel, MAX_VISIBLE_READINGS, serviceHistoryDetectors } from "./historyModel";
import { useServiceHistory } from "./useServiceHistory";
import { HistoryViewControls } from "@/features/charts/HistoryViewControls";
import { combineHistory, DEFAULT_HISTORY_PREFERENCE, historyInterval, presentHistory } from "@/features/charts/history-presentation";
import { summarizeDetection } from "@/features/charts/detection-summary";
import { useHistoryWidth } from "@/features/charts/use-history-width";
import type { HistoryPreference } from "@/types/telemetry-history";
import { forecastKeyEntries } from "@/features/charts/forecast-key";
import { latestScoreText } from "@/features/charts/latest-score";
import { ForecastCoverage, ForecastOptions } from "./ForecastControls";
import { SensorAttributions } from "@/features/workspace/SensorAttributions";
import { extractSensorAttributions } from "@/features/workspace/attributions";
import { ChartKey, type KeyEntry } from "@/features/charts/ChartKey";
import { AnomalyStrip } from "@/features/charts/AnomalyStrip";
import { monitorColors } from "@/features/charts/monitor-colors";
import { CHART_INSETS } from "@/features/charts/telemetry-chart";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import { forecastLeadKey, intervalCoverage } from "@/features/charts/forecast-evidence";
import { historyMarkers } from "@/domain/monitoring/monitorOrigin";
import { getLocalTimeZone } from "@/lib/locale";

type Inspection = { startMs: number; endMs: number };

export function MonitoringHistory({ service, inputs, connections, historyCache, initialReading }: {
  service: ActiveService; inputs: MonitoringInput[]; connections: SystemConnection[];
  historyCache?: ReadingHistoryCache; initialReading?: string;
}) {
  const { resolvedTheme, colors } = useChartColors();
  const key = `monitoring-chart:${historyCache?.owner ?? "local"}:${service.id}:${initialReading ?? "all"}`;
  const chartable = useMemo(() => {
    const numeric = inputs.filter(input => (input.stream.value_type ?? "number") === "number");
    return numeric.length ? numeric : inputs;
  }, [inputs]);
  const [chosen, setChosen] = useNavigationDraft<string[]>(`${key}:readings`,
    initialReading && chartable.some(input => input.stream.id === initialReading)
      ? [initialReading] : chartable.slice(0, MAX_VISIBLE_READINGS).map(input => input.stream.id));
  const [inspection, setInspection] = useNavigationDraft<Inspection | undefined>(`${key}:inspection`, undefined);
  const [preference, setPreference] = useNavigationDraft<HistoryPreference>(`${key}:presentation`, DEFAULT_HISTORY_PREFERENCE);
  const { ref: chartWidthRef, buckets } = useHistoryWidth();
  const [chosenLead, setChosenLead] = useNavigationDraft<string>(`${key}:lead`, "");
  const [showScores, setShowScores] = useNavigationDraft<boolean>(`${key}:scores`, false);
  const [showResiduals, setShowResiduals] = useNavigationDraft<boolean>(`${key}:residuals`, false);
  const selectedInputs = useMemo(() => {
    const retained = chartable.filter(input => chosen.includes(input.stream.id)).slice(0, MAX_VISIBLE_READINGS);
    return retained.length ? retained : chartable.slice(0, MAX_VISIBLE_READINGS);
  }, [chartable, chosen]);
  const history = useServiceHistory(service.id, selectedInputs, inputs, connections, historyCache);
  const timeZone = useMemo(() => getLocalTimeZone(), []);
  const histories = useMemo(() => new Map([...history.histories].map(([id, value]) => [id, value.telemetry])), [history.histories]);
  const operational = isScoring(service);
  const detectors = useMemo(() => serviceHistoryDetectors(service.id, history.monitoring.evidence, inputs),
    [service.id, history.monitoring.evidence, inputs]);
  const selection = useDetectorSelection(detectors, service.id);
  const { model: completeModel } = useMemo(() => buildServiceHistoryModel({ serviceId: service.id, inputs: selectedInputs, allInputs: inputs,
    histories, evidence: history.monitoring.evidence, dark: resolvedTheme === "dark", selectedDetectorIds: selection.selectedDetectorIds, operational }),
  [service.id, selectedInputs, inputs, histories, history.monitoring.evidence, resolvedTheme, selection.selectedDetectorIds, operational]);
  const forecasts = completeModel.forecasts ?? [];
  const lead = forecasts.some(forecast => forecastLeadKey(forecast.lead) === chosenLead) ? chosenLead : forecastLeadKey(forecasts[0]?.lead ?? null);
  const intervalLabel = "Calibrated interval";
  const origin = service.origin;
  const markers = useMemo(() => historyMarkers(origin?.history ?? []), [origin]);
  const rationale = origin?.rationale ?? undefined;
  const model = useMemo(() => ({ ...completeModel, intervalLabel, showResiduals, markers, rationale,
    forecasts: completeModel.forecasts?.filter(forecast => forecastLeadKey(forecast.lead) === lead),
    secondarySeries: completeModel.forecasts?.length && !showScores ? [] : completeModel.secondarySeries,
  }), [completeModel, intervalLabel, lead, showScores, showResiduals, markers, rationale]);
  const shownForecasts = model.forecasts ?? [];
  const coverage = useMemo(() => intervalCoverage(model.forecasts ?? []), [model.forecasts]);
  const latestAttributions = useMemo(() => {
    const labelById = new Map(inputs.map(item => [item.stream.id, item.stream.label]));
    const rows = history.monitoring.evidence.filter(item => item.monitor_id === service.id);
    for (let idx = rows.length - 1; idx >= 0; idx -= 1) {
      const items = extractSensorAttributions(rows[idx]?.detector_results, id => labelById.get(id) ?? id);
      if (items.length > 0) return items;
    }
    return [];
  }, [history.monitoring.evidence, inputs, service.id]);
  const domain = getChartDomain(model.extent);
  const description = `${selectedInputs.length} displayed ${selectedInputs.length === 1 ? "reading" : "readings"} of ${inputs.length} monitored ${inputs.length === 1 ? "input" : "inputs"}: ${selectedInputs.map(input => input.stream.label).join(", ")}. `
    + `${inputs.length > 1 ? (latestAttributions.length ? "Joint detector result with per-sensor contribution estimates. " : "Joint detector result across all inputs; no per-sensor attribution. ") : ""}`
    + `${forecasts.length ? `Observed values with the forecast${coverage.checked ? `, its ${intervalLabel} and ${coverage.outside} values outside it` : ""}; ${showResiduals ? "signed residuals below; " : ""}future times are estimated from recent cadence. ` : ""}Independent value scales, shared time, hover and zoom. Times in ${timeZone}.`;
  // One interval for the whole chart, so every pane's means and peaks cover the same spans of time.
  const displayModel = useMemo(() => {
    const shown = inspection && [inspection.startMs, inspection.endMs] as const;
    const interval = (span?: readonly [number, number]) => span && preference.mode !== "raw"
      ? historyInterval(span[1] - span[0], buckets, preference.windowMs) : undefined;
    const overviewMs = interval(model.extent), detailMs = interval(shown);
    const readings = model.readings.map(reading => {
      const view: HistoryPreference = reading.valueType === "boolean" ? { mode: "raw" } : preference;
      const overview = presentHistory(reading.data, view, buckets, undefined, overviewMs);
      return { ...reading, presentation: shown ? combineHistory(overview,
        presentHistory(reading.data, view, buckets, shown, detailMs), inspection) : overview };
    });
    return summarizeDetection({ ...model, readings }, detailMs ?? overviewMs ?? 0, buckets, shown);
  }, [model, preference, buckets, inspection]);
  const meanMs = displayModel.readings.find(reading => reading.presentation.representation === "mean")?.presentation.interval_ms;
  const option = useMemo(() => buildMonitoringChartOption({ model: displayModel, colors, timeZone, accessibleDescription: description,
    viewport: inspection ? { mode: "absolute", ...inspection } : { mode: "live" }, layout: "monitoring" }),
  [displayModel, colors, timeZone, description, inspection]);
  // The key names open dots only where the chart shows one.
  const anyMuted = useMemo(() => displayModel.secondarySeries.some(series =>
    series.data.some(point => point.observation?.alarmMuted)), [displayModel.secondarySeries]);
  const [gutter, setGutter] = useState<number>(CHART_INSETS.monitoring.left);
  const anyAlarm = model.readings.some(reading => reading.alarmSpans?.length);
  const scoreKey: KeyEntry[] = [{ kind: "above", label: "Above threshold, no anomaly", color: colors.foreground }];
  // The monitor keeps the colour it has on its reading's page, among the monitors that share that reading.
  const { services } = useMonitoringServices(true);
  const stripReading = initialReading ?? inputs[0]?.stream.id;
  const stripRows = useMemo(() => {
    const siblings = services.filter(item => stripReading !== undefined && item.reading_ids.includes(stripReading)).map(item => item.id);
    const spans = model.readings.flatMap(reading => reading.alarmSpans ?? []).sort((left, right) => left[0] - right[0]);
    return [{ id: service.id, name: service.display_name || service.id, spans,
      color: monitorColors([...siblings, service.id], resolvedTheme === "dark").get(service.id)! }];
  }, [services, stripReading, model.readings, service.id, service.display_name, resolvedTheme]);
  const inspect = useCallback((startMs: number, endMs: number) => {
    if (!domain || !Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) return;
    setInspection(current => current && Math.abs(current.startMs - startMs) < 1 && Math.abs(current.endMs - endMs) < 1
      ? current : { startMs, endMs });
  }, [domain, setInspection]);
  const zoom = (factor: number, offset = 0) => {
    if (!domain) return;
    const start = inspection?.startMs ?? domain[0], end = inspection?.endMs ?? domain[1];
    const width = Math.min(domain[1] - domain[0], Math.max(1, (end - start) * factor));
    const next = Math.max(domain[0], Math.min((start + end - width) / 2 + offset * (end - start), domain[1] - width));
    inspect(next, next + width);
  };
  const navigate = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget || !["+", "=", "-", "Home", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    if (event.key === "Home") setInspection(undefined);
    else if (event.key === "+" || event.key === "=") zoom(0.5);
    else if (event.key === "-") zoom(2);
    else zoom(1, event.key === "ArrowLeft" ? -0.2 : 0.2);
  };
  const loading = history.monitoring.loading || [...history.histories.values()].some(item => item.loading);
  const errors = [...new Set([history.monitoring.error, ...[...history.histories.values()].map(item => item.error)].filter(Boolean))];
  // Both requests keep polling, so a failure clears itself once the service answers again.
  const problem = errors.length ? `${errors.join(" ")} Retrying automatically.` : "";
  const phase = serviceState(service).label;
  const panes = model.readings.length + Number(Boolean(model.detectorInputs?.length) || Boolean(model.forecasts?.some(forecast => !forecast.readingId)))
    + (showResiduals ? model.forecasts?.length ?? 0 : 0) + new Set(model.secondarySeries.map(series => series.pane)).size;
  const latestSeries = completeModel.secondarySeries[0];
  const latest = latestSeries?.latestObservation;
  const latestScore = latestSeries && latestScoreText(latestSeries);
  return <section ref={chartWidthRef} className="ex-preview-history mn-history" aria-label="Monitoring history">
    <div className="ex-preview-section-heading"><h3>{forecasts.length ? "Forecast" : "Inputs and detection"}</h3>
      {model.extent && <div className="ex-history-tools" role="group" aria-label="Chart controls">
        {forecasts.length > 0 && <ForecastOptions forecasts={forecasts} lead={lead} onLead={setChosenLead}
          showResiduals={showResiduals} onResiduals={setShowResiduals} showScores={showScores} onScores={setShowScores} />}
        {model.readings.some(reading => reading.valueType !== "boolean") && <HistoryViewControls value={preference} onChange={setPreference} intervalMs={meanMs} />}
        <button aria-label="Zoom in" title="Zoom in" disabled={!domain} onClick={() => zoom(0.5)}><Plus size={15} /></button>
        <button aria-label="Zoom out" title="Zoom out" disabled={!inspection} onClick={() => zoom(2)}><Minus size={15} /></button>
        <button aria-label={inspection ? "Return to live" : "Live"} title={inspection ? "Return to live" : "Live"} disabled={!inspection} onClick={() => setInspection(undefined)}><RotateCcw size={14} /></button>
      </div>}
    </div>
    {!forecasts.length && inputs.length > 1 && <p className="mn-history-scope">
      {latestAttributions.length > 0
        ? `Joint result across all ${inputs.length} inputs with per-sensor contribution estimates. Display selection does not change detection.`
        : `Joint result across all ${inputs.length} inputs. Display selection does not change detection.`}</p>}
    {chartable.length > 1 && <details className="mn-history-readings"><summary>Displayed readings · {selectedInputs.length} of {chartable.length}</summary>
      <fieldset><legend>Choose up to {MAX_VISIBLE_READINGS} readings to display</legend>{chartable.map(input => {
        const checked = selectedInputs.some(selected => selected.stream.id === input.stream.id);
        return <label key={input.stream.id} title={input.path}><input type="checkbox" checked={checked}
          disabled={checked ? selectedInputs.length === 1 : selectedInputs.length >= MAX_VISIBLE_READINGS}
          onChange={() => setChosen(checked ? selectedInputs.filter(selected => selected.stream.id !== input.stream.id).map(selected => selected.stream.id)
            : [...selectedInputs.map(selected => selected.stream.id), input.stream.id])} />
          <span>{input.stream.label}{input.stream.unit && <small>{input.stream.unit}</small>}</span></label>;
      })}</fieldset>
    </details>}
    {selection.controlCatalog.length > 1 && <TelemetryDetectorControls detectors={selection.controlCatalog}
      selected={selection.selectedDetectorIds} unavailableIds={selection.unavailableIds} onSelect={selection.onSelect} />}
    {model.extent ? <>
      {!latest && <p className="ex-history-monitoring" role="status">{loading ? "Loading history…" : `${phase} · awaiting evaluated observations`}</p>}
      <div className="ex-history-navigation" role="group" aria-label="Chart navigation" tabIndex={0} onKeyDown={navigate}
        style={{ height: `${panes * 148 + 60 + (forecasts.length ? model.readings.length * 60 : 0)}px` }}>
        <EChart option={option} resolvedTheme={resolvedTheme} accessibleDescription={description} onViewportChange={inspect} onGutter={setGutter}
          className="mn-history-chart" />
      </div>
      <AnomalyStrip rows={stripRows} domain={inspection ? [inspection.startMs, inspection.endMs] : domain} inset={{ ...CHART_INSETS.monitoring, left: gutter }} />
      <ChartKey entries={[...(shownForecasts.length ? forecastKeyEntries(shownForecasts, intervalLabel, colors.outsideInterval, colors.primary) : []),
        ...(!forecasts.length || showScores ? scoreKey : []),
        ...(anyAlarm ? [{ kind: "alarm" as const, label: "Anomaly", color: colors.alarmBoundary }] : []),
        ...(anyMuted ? [{ kind: "muted" as const, label: service.shadow ? "Recorded in shadow, not raised" : "Muted anomaly", color: colors.alarmBoundary }] : [])]} />
      <ForecastCoverage forecasts={shownForecasts} coverage={coverage} />
    </> : <div className={`mn-history-empty${problem && !loading ? " is-error" : ""}`} role="status">
      <strong>{loading ? "Loading recorded inputs…" : problem ? "History could not be loaded" : "Waiting for recorded inputs and detector results"}</strong>
      {!loading && <span>{problem || `${phase}. The chart appears with the first recorded inputs.`}</span>}
    </div>}
    {latest && (!forecasts.length || showScores) && <output className="mn-history-result" aria-label="Latest detector result">
      <span>Latest {inputs.length > 1 ? "joint " : ""}result · {formatChartTime(latest.timeMs, timeZone, "tooltip")}</span>
      <strong>{latestScore!.headline}</strong>
      <span>{latestScore!.detail} · Service alarm {alarmText(latest)}</span>
    </output>}
    {latestAttributions.length > 0 && <SensorAttributions items={latestAttributions} heading="Latest sensor contributions" note="Estimated share of the latest joint score." />}
    {model.extent && problem && <p className="mn-history-problem" role="status">{problem}</p>}
  </section>;
}
