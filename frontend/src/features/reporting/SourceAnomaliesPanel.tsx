import { useMemo } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useNow } from "@/hooks/use-now";
import { dayKey, formatDay, formatExactDateTime } from "@/lib/format-time";
import { LOCALE } from "@/lib/locale";
import type { ExplorerNode } from "@/domain/system/navigationIndex";
import type { Alarm, AlarmQuery } from "@/types/telemetry";
import { AnomalyRow } from "./AnomalyRow";
import { useAlarmEvents } from "./useAlarmEvents";
import "./reporting.css";

/** Recent anomalies for the selected catalogue source, shown on the Source page's Anomalies tab. */
export function SourceAnomaliesPanel({ node, streamIds }: { node: ExplorerNode; streamIds: string[] }) {
  const navigate = useNavigate();
  const query = useMemo((): AlarmQuery => ({ reading_ids: [...streamIds], limit: 50 }), [streamIds]);
  const events = useAlarmEvents(query, undefined);
  const { result, error, busy, loadingOlder } = events;
  const page = result?.page;
  const items = useMemo(() => page?.items ?? [], [page]);
  const count = page?.summary.count ?? 0;
  const now = useNow();
  const days = useMemo(() => {
    const groups: { key: string; label: string; rows: Alarm[] }[] = [];
    for (const alarm of items) {
      const key = dayKey(alarm.timestamp);
      if (groups[groups.length - 1]?.key !== key) groups.push({ key, label: formatDay(alarm.timestamp, now), rows: [] });
      groups[groups.length - 1]!.rows.push(alarm);
    }
    return groups;
  }, [items, now]);
  const reportingHref = `/anomalies?scope=${encodeURIComponent(node.key)}`;

  return <section className="source-anomalies" aria-label="Source anomalies" aria-busy={busy}>
    <div className="source-anomalies-header">
      <span className="ex-muted" role="status">
        {page ? `${count.toLocaleString(LOCALE)} ${count === 1 ? "event" : "events"}` : busy ? "Loading anomalies…" : ""}
      </span>
      <div className="source-anomalies-actions">
        <Link className="ex-collection-action" to={reportingHref}>Open in Reporting</Link>
      </div>
    </div>
    {error && <p role="alert" className="ex-banner ex-error">Anomalies could not be loaded: {error}.
      <button type="button" onClick={() => void events.load()}>Retry</button></p>}
    <table className="rp-table">
      <thead><tr>
        <th scope="col" className="rp-source-heading">Source</th>
        <th scope="col" className="rp-detection-heading">Detection</th>
        <th scope="col" className="rp-readings-heading">Involved signals</th>
        <th scope="col" className="rp-result-heading">Result</th>
        <th scope="col"><span className="sr-only">Actions</span></th>
      </tr></thead>
      {!page && busy ? <tbody><tr className="rp-message"><td colSpan={5}>Loading anomalies…</td></tr></tbody>
        : !days.length ? <tbody><tr className="rp-message"><td colSpan={5}>{error ? "Events are unavailable." : "No anomalies recorded for this source."}</td></tr></tbody>
        : days.map(day => <tbody key={day.key}><tr className="rp-day"><th colSpan={5} scope="rowgroup"><span>{day.label}</span></th></tr>
          {day.rows.map(alarm => <AnomalyRow key={alarm.alarm_id} alarm={alarm} selected={false} canDelete={false}
            disabled={busy || !!error} onSelect={() => undefined}
            onNavigate={href => navigate(href)}
            onDelete={() => undefined} />)}
        </tbody>)}
    </table>
    {page?.next && <div className="rp-more"><Button variant="outline" size="sm" disabled={busy || loadingOlder}
      onClick={() => void events.loadOlder()} title={`Loaded ${items.length} of ${count} events as of ${result ? formatExactDateTime(result.updatedAt) : "now"}`}>
      {loadingOlder ? "Loading older events…" : `Load older events (${Math.max(0, count - items.length).toLocaleString(LOCALE)} more)`}</Button></div>}
  </section>;
}
