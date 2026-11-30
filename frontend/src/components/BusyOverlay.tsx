import type { ReactNode } from "react";
import { CircleCheck, LoaderCircle, TriangleAlert } from "lucide-react";
import { useBusyArea } from "@/hooks/use-busy-area";
import "./busy-overlay.css";

/** What an area is busy with. Without a share or steps it says so with a spinner and a moving line. */
export type BusyState = {
  label: string;
  detail?: ReactNode;
  /** Anything but busy stops the motion: an error shows a warning, done a check. They stay until an action is taken. */
  tone?: "busy" | "error" | "done" | "stopped";
  /** Whole percent done, when it is known. */
  progress?: number;
  progressLabel?: string;
  /** The steps of a known sequence, and the one under way. */
  steps?: { labels: readonly string[]; current: number };
  /** Anything else the member needs to read: a list of issues, a note. */
  body?: ReactNode;
  /** A quiet way out (Cancel) or the next step (Back to setup). */
  actions?: ReactNode;
};

/**
 * Covers the nearest positioned ancestor while it is busy; nothing without a state. It fades in after a
 * short delay, so work that ends sooner never shows it. What it covers is locked with `inert`
 * (`useBusyArea`, or the attribute where the covered parts are known).
 */
export function BusyOverlay({ state, align = "center" }: { state: BusyState | undefined; align?: "center" | "top" }) {
  if (!state) return null;
  const { label, detail, tone = "busy", progress, progressLabel, steps, body, actions } = state;
  const error = tone === "error";
  const still = tone !== "busy";
  const share = progress === undefined ? undefined : Math.max(0, Math.min(100, Math.round(progress)));
  return <div className={`busy-overlay busy-overlay--${align}${still ? ` busy-overlay--${tone}` : ""}`}>
    {!still && share === undefined && <span className="busy-overlay-line" aria-hidden="true" />}
    <div className="busy-overlay-body">
      {error ? <TriangleAlert className="busy-overlay-icon" size={22} aria-hidden="true" />
        : tone === "done" ? <CircleCheck className="busy-overlay-icon" size={22} aria-hidden="true" />
        : !still && share === undefined && <LoaderCircle className="busy-overlay-icon busy-overlay-spinner" size={22} aria-hidden="true" />}
      <div className="busy-overlay-text" role={error ? "alert" : "status"}>
        <h3>{label}</h3>
        {detail && <p>{detail}</p>}
      </div>
      {share !== undefined && <div className="busy-overlay-progress" role="progressbar" aria-label={progressLabel ?? label}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={share}><span style={{ width: `${share}%` }} /></div>}
      {steps && <ol className="busy-overlay-steps">
        {steps.labels.map((step, index) => <li key={step}
          className={index < steps.current ? "is-done" : index === steps.current ? "is-current" : undefined}
          aria-current={index === steps.current ? "step" : undefined}>{step}</li>)}
      </ol>}
      {body}
      {actions && <div className="busy-overlay-actions">{actions}</div>}
    </div>
  </div>;
}

/** A plain area that a busy state covers. */
export function BusyArea({ state, align, className, children }: {
  state: BusyState | undefined; align?: "center" | "top"; className?: string; children: ReactNode;
}) {
  const { ref, "aria-busy": busy } = useBusyArea<HTMLDivElement>(state);
  return <div ref={ref} className={`busy-area${className ? ` ${className}` : ""}`} aria-busy={busy}>
    {children}
    <BusyOverlay state={state} align={align} />
  </div>;
}
