import { useDeferredValue, useEffect, useMemo, useRef } from "react";
import { useNavigationDraft } from "@/lib/navigation-draft";
import { Link } from "react-router-dom";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Pin, Search } from "lucide-react";
import type { ActiveService } from "@/types/monitoring";
import { RelativeTime } from "@/components/RelativeTime";
import { serviceName, serviceProblem, type MonitoringIndex } from "@/domain/monitoring/serviceModel";
import { serviceState } from "@/lib/monitor-state";
import { LOCALE } from "@/lib/locale";

type Props = {
  draftKey?: string; services: ActiveService[]; index: MonitoringIndex; ready: boolean; error: string;
  /** Stopped or deleted monitors; they show only under their own filter. */
  ended?: ActiveService[];
  favourites: Set<string>; onFavourite: (id: string) => void; onOpen: (id: string) => void; onRetry: () => void;
  serviceHref?: (id: string) => string;
};

const NO_ENDED: ActiveService[] = [];

export function MonitoringServiceList({ draftKey, services, ended = NO_ENDED, index, ready, error, favourites, onFavourite, onOpen, onRetry, serviceHref }: Props) {
  const [query, setQuery] = useNavigationDraft(draftKey && `${draftKey}:query`, "");
  const deferred = useDeferredValue(query);
  const [filter, setFilter] = useNavigationDraft(draftKey && `${draftKey}:filter`, "all");
  const [offset, setOffset] = useNavigationDraft(draftKey && `${draftKey}:offset`, 0);
  const restored = useRef(false);
  const scroll = useRef<HTMLDivElement>(null);
  const rows = useMemo(() => [...services, ...ended].map(service => {
    const inputs = index.inputs.get(service.id) ?? [];
    const name = serviceName(service, inputs);
    const place = [...new Set(inputs.map(input => input.place))].join(" · ");
    const readings = inputs.map(input => input.stream.label);
    const state = serviceState(service);
    const problem = state.category === "attention" ? serviceProblem(service, inputs) : undefined;
    // Problems first, then favourites, then everything else by name.
    const rank = state.category === "attention" ? 0 : favourites.has(service.id) ? 1 : 2;
    return { service, name, place, readings, state, problem, rank,
      search: `${name} ${place} ${service.model_type ?? ""} ${readings.join(" ")} ${service.reading_ids.join(" ")}`.toLocaleLowerCase() };
  }).sort((a, b) => a.rank - b.rank || a.name.localeCompare(b.name, LOCALE) || a.service.id.localeCompare(b.service.id, LOCALE)), [services, ended, index, favourites]);
  const matching = useMemo(() => rows.filter(row => !deferred || row.search.includes(deferred.toLocaleLowerCase())), [rows, deferred]);
  // Ended monitors show only under Ended, never under All or another filter.
  const inFilter = useMemo(() => (row: (typeof rows)[number], id: string) => id === "ended" ? row.state.category === "ended"
    : row.state.category !== "ended" && (id === "all" || (id === "favourites" ? favourites.has(row.service.id) : row.state.category === id)), [favourites]);
  const shown = useMemo(() => matching.filter(row => inFilter(row, filter)), [matching, inFilter, filter]);
  const count = (id: string) => matching.filter(row => inFilter(row, id)).length;
  // Keep this imperative viewport adapter outside React Compiler memoization.
  // eslint-disable-next-line react-hooks/incompatible-library
  const virtual = useVirtualizer({ count: shown.length, getScrollElement: () => scroll.current, estimateSize: () => 76,
    getItemKey: position => shown[position]!.service.id, overscan: 6 });
  useEffect(() => {
    if (ready && scroll.current && !restored.current) { scroll.current.scrollTop = offset; restored.current = true; }
  }, [ready, offset]);
  const filters = [{ id: "all", label: "All" }, { id: "monitoring", label: "Watching" }, { id: "preparing", label: "Preparing" }, { id: "stopped", label: "Stopped" },
    ...(filter === "attention" || rows.some(row => row.state.category === "attention") ? [{ id: "attention", label: "Attention" }] : []),
    ...(filter === "favourites" || favourites.size ? [{ id: "favourites", label: "Pinned" }] : []),
    ...(filter === "ended" || ended.length ? [{ id: "ended", label: "Ended" }] : [])];
  return <section className="mn-services" aria-label="Monitors">
    {error && <p className="ex-banner ex-error" role="alert">{error}<button onClick={onRetry}>Retry</button></p>}
    {!ready && !error ? <p className="mn-loading" role="status">Loading monitors…</p> : ready && !services.length && !ended.length ?
      <div className="mn-empty"><h2>No monitors</h2><p>Create a monitor to watch readings from the catalogue.</p></div> : ready && <>
      <div className="mn-list-tools"><div className="mn-filters" aria-label="Filter monitors">
        {filters.map(item => {
          const total = count(item.id);
          return <button key={item.id} aria-pressed={filter === item.id} onClick={() => { setFilter(item.id); scroll.current?.scrollTo?.(0, 0); }}>
            {item.label} <span className={`mn-filter-count${item.id === "attention" && total > 0 ? " is-alert" : ""}`}>{total.toLocaleString(LOCALE)}</span></button>;
        })}
      </div><label className="mn-search"><Search size={15} aria-hidden="true" /><input type="search" aria-label="Search monitors" placeholder="Find a monitor…" value={query}
        onChange={event => { setQuery(event.target.value); scroll.current?.scrollTo?.(0, 0); }} /></label></div>
      <div role="table" aria-label="Monitor list" aria-rowcount={shown.length + 1} aria-colcount={5}>
        <div className="mn-row mn-table-head" role="row"><span role="columnheader">Monitor</span><span role="columnheader">Readings</span><span role="columnheader">Phase</span>
          <span role="columnheader" className="mn-service-alarms">Anomalies 24 h</span><span role="columnheader" className="ex-sr-only">Favourite</span></div>
        <div className="mn-table-scroll" ref={scroll} onScroll={event => setOffset(event.currentTarget.scrollTop)} role="rowgroup" style={{ height: `min(${Math.max(76, virtual.getTotalSize())}px, max(320px, calc(100dvh - 260px)))` }}>
          <div className="mn-virtual-rows" style={{ height: virtual.getTotalSize() }}>
            {virtual.getVirtualItems().map(item => {
              const row = shown[item.index]!; const service = row.service; const progress = service.operational_status.progress;
              return <div role="row" aria-rowindex={item.index + 2} className="mn-row mn-service-row" key={service.id} data-index={item.index} ref={virtual.measureElement} style={{ transform: `translateY(${item.start}px)` }}>
                <div role="cell" className="mn-service-identity"><Link title={row.name} data-service-index={item.index} to={serviceHref?.(service.id) ?? `/?service=${encodeURIComponent(service.id)}`} onKeyDown={event => {
                  if (event.metaKey || event.ctrlKey || event.altKey || !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
                  event.preventDefault();
                  const next = event.key === "Home" ? 0 : event.key === "End" ? shown.length - 1 : Math.max(0, Math.min(shown.length - 1, item.index + (event.key === "ArrowDown" ? 1 : -1)));
                  virtual.scrollToIndex(next, { align: "auto" });
                  requestAnimationFrame(() => requestAnimationFrame(() => scroll.current?.querySelector<HTMLAnchorElement>(`[data-service-index="${next}"]`)?.focus()));
                }} onClick={event => {
                  if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                  event.preventDefault(); onOpen(service.id);
                }}>{row.name}</Link>
                  <small className="mn-service-place" title={row.place}>{row.place}</small>
                  <small className={`mn-mobile-scope${row.problem ? " is-problem" : ""}`}>{row.problem ? <Problem {...row.problem} />
                    : [row.place.split(" · ")[0], row.readings.join(", ")].filter(Boolean).join(" · ")}</small></div>
                <div role="cell" className="mn-service-inputs" title={row.readings.join(", ")}>
                  {row.readings.slice(0, 2).map((label, position) => <span key={position} className="mn-reading">{label}</span>)}
                  {row.readings.length > 2 && <span className="mn-reading-more">+{row.readings.length - 2}</span>}</div>
                <div role="cell" className="mn-service-state">
                  <span className={`mn-state mn-state--${row.state.tone}${row.state.category === "preparing" ? " is-preparing" : service.shadow && row.state.category === "monitoring" ? " is-shadow" : ""}`}>{row.state.label}</span>
                  {progress && progress.target > 0 && <span className="mn-row-progress"><span><span style={{ width: `${Math.min(100, progress.current / progress.target * 100)}%` }} /></span>
                    <small>{progress.current.toLocaleString(LOCALE)} / {progress.target.toLocaleString(LOCALE)}</small></span>}
                  {row.problem && <small className="mn-problem" title={row.problem.text}><Problem {...row.problem} /></small>}
                  <MobileAlarms service={service} /></div>
                <div role="cell" className="mn-service-alarms"><AlarmCell service={service} /></div>
                <div role="cell">{row.state.category !== "ended" && <button className="mn-favourite ex-icon-button" aria-pressed={favourites.has(service.id)} aria-label={`${favourites.has(service.id) ? "Unpin" : "Pin"} ${row.name}`}
                  onClick={() => onFavourite(service.id)}><Pin size={15} aria-hidden="true" /></button>}</div>
              </div>;
            })}
          </div>
          {!shown.length && <p className="mn-no-matches" role="status">No matching monitors.</p>}
        </div>
      </div>
    </>}
  </section>;
}

function Problem({ text, since }: { text: string; since?: string }) {
  return <>{text}{since && <RelativeTime value={since} />}</>;
}

/** The alarms of the last day and when the last one came; shadow monitors raise none. */
function AlarmCell({ service }: { service: ActiveService }) {
  if (service.shadow) return <span className="mn-alarm-none" title="Shadow monitors raise no anomalies">—</span>;
  if (!service.last_alarm_at) return <span className="mn-alarm-none" title="No anomaly in the last 30 days">—</span>;
  const count = service.alarms_24h ?? 0;
  return <>
    <span className={count ? "mn-alarm-count" : "mn-alarm-none"}>{count.toLocaleString(LOCALE)}</span>
    <small>Last: <RelativeTime value={service.last_alarm_at} mode="age" /></small>
  </>;
}

function MobileAlarms({ service }: { service: ActiveService }) {
  const count = service.alarms_24h ?? 0;
  if (service.shadow || !count) return null;
  return <small className="mn-mobile-alarms">{count.toLocaleString(LOCALE)} {count === 1 ? "anomaly" : "anomalies"} · <RelativeTime value={service.last_alarm_at} mode="age" /></small>;
}
