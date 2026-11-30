import type { SourceTone } from "@/types/source-state";
import "./source-state.css";

/**
 * The circle a reading or broker shows: colour says whether it needs you, fill
 * whether values arrive. It is hidden from assistive technology, so the caller
 * names the state in text, as the label's tooltip shows it on hover.
 */
export function SourceDot({ tone, filled, label }: { tone: SourceTone; filled: boolean; label: string }) {
  return <span className="source-dot" data-tone={tone} data-filled={filled || undefined} title={label} aria-hidden="true" />;
}

/** A faint count of anomalies beside a name, capped at 99+. */
export function AnomalyCount({ count }: { count: number }) {
  if (count <= 0) return null;
  const text = count > 99 ? "99+" : String(count);
  return <span className="source-anomaly-count" aria-hidden="true" title={`${count === 1 ? "1 anomaly" : `${count} anomalies`} in the last 24 hours`}>{text}</span>;
}
