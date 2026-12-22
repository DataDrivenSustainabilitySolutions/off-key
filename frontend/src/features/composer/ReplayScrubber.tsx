import { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, Pause, Play, SkipBack, SkipForward } from "lucide-react";
import { SensorAttributions } from "@/components/SensorAttributions";
import type { SensorAttributionItem } from "@/lib/attributions";
import { dateTimeFormat } from "@/lib/locale";
import type { Recording } from "./recording";

const TIME = dateTimeFormat({ year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
/** Ticks a second while playing. */
const PACE = 20;

/** Steps through a recording's ticks; the canvas shows every port's value at the current one. */
export function ReplayScrubber({ recording, tick, events, onTick, notice, caption, attributions }: {
  recording: Recording;
  tick: number;
  /** Ticks at which anything fired, in order. */
  events: number[];
  onTick: (tick: number) => void;
  notice?: string;
  /** Where the recording came from, when it was not opened as a file. */
  caption?: string;
  /** Normalized per-sensor attributions at the current tick, when present. */
  attributions?: readonly SensorAttributionItem[];
}) {
  const last = recording.ticks.length - 1;
  const [play, setPlaying] = useState(false);
  const playing = play && tick < last;
  useEffect(() => {
    if (!playing) return;
    const timer = window.setTimeout(() => {
      onTick(tick + 1);
      if (tick + 1 >= last) setPlaying(false);
    }, 1000 / PACE);
    return () => window.clearTimeout(timer);
  }, [playing, tick, last, onTick]);
  const go = (at: number) => { setPlaying(false); onTick(at); };
  const previous = [...events].reverse().find(at => at < tick);
  const next = events.find(at => at > tick);
  const time = recording.ticks[tick]?.time;
  const firedHere = events.includes(tick);
  const { failure } = recording;
  return <section className="cp-replay" aria-label="Replay">
    <div className="cp-replay-head">
      <strong>Replay</strong>
      {last >= 0 && <span className="cp-muted">Tick {tick + 1} of {recording.ticks.length}{time !== undefined && ` · ${TIME.format(time)}`}</span>}
      <span className="cp-muted">Recorded {TIME.format(recording.header.from)} to {TIME.format(recording.header.to)}</span>
      <span className="cp-muted">{events.length} {events.length === 1 ? "tick" : "ticks"} where something fired</span>
    </div>
    {caption && <p className="cp-muted">{caption}</p>}
    {notice && <p className="cp-replay-notice" role="status">{notice}</p>}
    {failure && <p className="cp-error" role="alert">
      The replay stopped at {TIME.format(failure.time)}, where {failure.node} failed: {failure.reason}</p>}
    {last >= 0 && <><div className="cp-replay-track">
      <input type="range" min={0} max={last} value={tick} aria-label="Tick" aria-valuetext={`Tick ${tick + 1} of ${last + 1}${firedHere ? ", something fired" : ""}`}
        onChange={event => go(Number(event.target.value))} />
      <div className="cp-replay-marks" aria-hidden>
        {events.map(at => <span key={at} style={{ left: `${(at / Math.max(last, 1)) * 100}%` }} />)}
      </div>
    </div>
    <div className="cp-replay-actions">
      <button type="button" disabled={previous === undefined} onClick={() => previous !== undefined && go(previous)}>
        <SkipBack size={14} aria-hidden />Previous event</button>
      <button type="button" aria-label="Previous tick" disabled={tick === 0} onClick={() => go(tick - 1)}><ChevronLeft size={14} aria-hidden /></button>
      <button type="button" onClick={() => setPlaying(!playing)} disabled={tick >= last}>
        {playing ? <><Pause size={14} aria-hidden />Pause</> : <><Play size={14} aria-hidden />Play</>}</button>
      <button type="button" aria-label="Next tick" disabled={tick >= last} onClick={() => go(tick + 1)}><ChevronRight size={14} aria-hidden /></button>
      <button type="button" disabled={next === undefined} onClick={() => next !== undefined && go(next)}>
        Next event<SkipForward size={14} aria-hidden /></button>
    </div></>}
    {attributions && attributions.length > 0 && (
      <SensorAttributions
        items={attributions}
        heading="Sensor contributions at this tick"
        note="Share of the joint anomaly score."
      />
    )}
  </section>;
}
