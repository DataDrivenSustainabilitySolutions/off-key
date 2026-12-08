import type { Alarm } from "@/types/telemetry";
import type { TrackerResult, ChartEvidence } from "@/types/monitoring";

/** A static-baseline tracker that has tested once and stays below its threshold. */
export const trackerResult = (overrides: Partial<TrackerResult> = {}): TrackerResult => {
  const value = overrides.statistic_value === undefined ? 2 : overrides.statistic_value;
  return {
    tracker_id: "primary", betting_function: "power", betting_parameters: {}, alarm_statistic: "restarted_martingale",
    statistic_value: value, statistic_is_infinite: false, log_statistic_value: value === null ? null : Math.log(value),
    statistics: {}, e_value: 1, e_value_is_infinite: false, log_e_value: 0, threshold: 100,
    threshold_horizon: null, threshold_window_position: null, threshold_window_reset: false,
    alarm_fired: false, alarm_muted: false, alarm_active: false, alarm_count: 0, tested_count: 1,
    ...overrides,
  };
};

/** What an evidence row holds beyond its score, empty. */
export const noDetail = (): Pick<ChartEvidence, "tracker_results" | "detector_results" | "detector_inputs" | "forecasts" | "muted"> => ({
  tracker_results: [], detector_results: [], detector_inputs: [], forecasts: [], muted: false,
});

/** One evidence row; callers pass the monitor, time and every value they assert on. */
export const chartEvidence = (
  overrides: Partial<ChartEvidence> & Pick<ChartEvidence, "monitor_id" | "timestamp">,
): ChartEvidence => ({
  sequence_number: 1, reading_ids: ["L1"], input_timestamps: { L1: overrides.timestamp },
  strategy: "static_baseline", restarted_martingale: null, threshold: 100, alarm: false, muted: false,
  tracker_results: [], detector_results: [], detector_inputs: [], forecasts: [], created: overrides.timestamp,
  ...overrides,
});

/** A univariate alarm on reading L1 of device charger-1; callers pass what they assert on. */
export const alarm = (overrides: Partial<Alarm> = {}): Alarm => {
  const readingIds = overrides.reading_ids ?? ["L1"];
  return {
    alarm_id: "alarm-1", timestamp: "2026-05-19T08:00:00.000Z", device_id: "charger-1", device_label: "Charger 1",
    reading_ids: readingIds, reading_labels: Object.fromEntries(readingIds.map(id => [id, id])),
    multivariate: false, alarm_type: "ml_tailprob_univariate", value: 0.004, value_type: "tail_pvalue", monitor_id: null,
    ...overrides,
  };
};
