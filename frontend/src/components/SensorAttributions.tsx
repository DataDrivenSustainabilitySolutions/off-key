import type { SensorAttributionItem } from "@/lib/attributions";
import "./SensorAttributions.css";

export function SensorAttributions({
  items,
  heading = "Sensor contributions",
  note,
}: {
  items: readonly SensorAttributionItem[];
  heading?: string;
  note?: string;
}) {
  if (!items.length) return null;
  return (
    <section className="sa-box" aria-label={heading}>
      <div className="sa-header">
        <strong>{heading}</strong>
        {note && <span className="sa-note">{note}</span>}
      </div>
      <ul className="sa-list">
        {items.map(item => (
          <li key={`${item.detectorId}:${item.target}`} className="sa-row">
            <div className="sa-row-top">
              <span className="sa-label" title={item.target}>{item.label}</span>
              <span className="sa-meta">
                <strong>{item.percent}%</strong>
                <small>{item.score.toFixed(2)}</small>
              </span>
            </div>
            <div className="sa-bar" aria-hidden="true">
              <span className="sa-bar-fill" style={{ width: `${item.percent}%` }} />
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
