import { useId, useState } from "react";
import { alarmBudget, budgetCount, budgetNumber, budgetPeriod, scoresPerAlarm, withAlarmShare } from "./alarmBudget";
import { AUTOMATIC_ABOVE, automaticWindow, minimumWindow, rateForWindow, windowTerms } from "./calibrationWindow";
import type { PipelineComponent } from "./contracts";
import type { GraphDocument } from "./model";
import { roughDuration } from "./startup";
import type { HistoryMode } from "./types";
import { LOCALE } from "@/lib/locale";

const count = (value: number) => value.toLocaleString(LOCALE);

/** "5 h (18,000 observations)" with an interval, otherwise "18,000 observations". */
function length(observations: number, interval?: number) {
  const amount = `${count(observations)} ${observations === 1 ? "observation" : "observations"}`;
  return interval ? `${roughDuration(observations * interval)} (${amount})` : amount;
}

/** How often scores may cross the boundary, in the words the alarm setting uses. */
function rateText(share: number, interval?: number) {
  if (!interval) return `One score in ${count(scoresPerAlarm(share))}`;
  const period = budgetPeriod(share, interval);
  return `${count(budgetNumber(budgetCount(share, interval, period)))} ${period.label}`;
}

/** How long the design calibrates, where an alarm rate sizes it: automatically, from that rate,
 * or as many observations as are set. A window too short for the rate says so here, with the two
 * ways out: a longer window, or more scores above the boundary. */
export function CalibrationLengthSetting({
  document, components, interval, readOnly, onChange,
}: {
  document: GraphDocument;
  components: PipelineComponent[];
  /** Seconds between observations, when every reading has a measured interval. */
  interval?: number;
  readOnly: boolean;
  onChange: (document: GraphDocument, history?: HistoryMode) => void;
}) {
  const mode = useId();
  const field = useId();
  const errorId = useId();
  const [text, setText] = useState<string>();
  const definition = document.definition;
  const settings = definition.settings;
  const terms = windowTerms(definition, components);
  const budget = alarmBudget(definition, components);
  if (!terms || !budget) return null;
  const automatic = !!settings.calibration_window_automatic;
  const window = settings.calibration_window_size;
  const minimum = minimumWindow(terms);
  const chosen = automaticWindow(terms);
  const set = (change: Partial<typeof settings>) =>
    onChange({ ...document, definition: { ...definition, settings: { ...settings, ...change } } }, "setting:calibration");
  const shown = text ?? String(window);
  const typed = shown.trim() === "" ? NaN : Number(shown);
  const error = Number.isInteger(typed) && typed >= 1 && typed <= 1_000_000 ? ""
    : shown.trim() === "" ? "Enter a number."
      : !Number.isInteger(typed) ? "Enter a whole number."
        : typed < 1 ? "Use at least 1." : "Use at most 1,000,000.";
  const looser = rateForWindow(terms, window);
  return (
    <div className="pl-field pl-calibration-length">
      <label htmlFor={mode}>Calibration</label>
      <div className="pl-budget-value">
        <select id={mode} value={automatic ? "automatic" : "custom"} disabled={readOnly}
          onChange={(event) => {
            setText(undefined);
            set(event.target.value === "automatic"
              ? { calibration_window_automatic: true, calibration_window_size: chosen }
              : { calibration_window_automatic: false });
          }}>
          <option value="automatic">Automatic</option>
          <option value="custom">Custom</option>
        </select>
        {automatic && <span>{length(window, interval)}</span>}
      </div>
      {!automatic && <label className="pl-field">
        <span>Calibration observations</span>
        <input id={field} type="number" inputMode="numeric" step={1} min={1} max={1_000_000} value={shown}
          disabled={readOnly} aria-invalid={!!error} aria-describedby={error ? errorId : undefined}
          onChange={(event) => {
            const next = event.target.value;
            setText(next);
            const value = Number(next);
            if (next.trim() !== "" && Number.isInteger(value) && value >= 1 && value <= 1_000_000)
              set({ calibration_window_size: value });
          }}
          onBlur={() => setText(undefined)} />
        {error && <small className="pl-field-error" id={errorId}>{error} The last valid value is kept.</small>}
      </label>}
      <p className="pl-help">
        {automatic
          ? `Enough for about ${AUTOMATIC_ABOVE} scores above the boundary, so the rate it keeps is steady. `
          : interval ? `That is ${roughDuration(window * interval)}. ` : ""}
        The monitor alarms only after calibration, and the boundary ranks each score against this
        many of the latest ones.{window < minimum ? "" : ` It needs at least ${length(minimum, interval)}.`}
      </p>
      {window < minimum && <div className="pl-warning pl-shortfall" role="status">
        <p>
          {rateText(budget.share, interval)} needs at least {length(minimum, interval)} of calibration;{" "}
          {length(window, interval)} {window === 1 ? "is" : "are"} set.
          {" "}With fewer, one spike can become the boundary, or the boundary follows a lasting change before the
          alarm fires.
        </p>
        {!readOnly && <div className="pl-shortfall-fixes">
          <button type="button" onClick={() => { setText(undefined); set({ calibration_window_size: minimum }); }}>
            Use {interval ? roughDuration(minimum * interval) : count(minimum)}
          </button>
          {looser > 0 && looser < 1 && <button type="button"
            onClick={() => onChange(withAlarmShare(document, budget, looser * (1 + 1e-5)), "setting:budget")}>
            Allow {rateText(looser, interval).toLowerCase()} instead
          </button>}
        </div>}
      </div>}
    </div>
  );
}
