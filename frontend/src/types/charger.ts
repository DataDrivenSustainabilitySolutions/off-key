export type { Alarm, AlarmDeletionPreview, AlarmDetail, AlarmPage, AlarmQuery, AlarmSelection } from "./api.generated";

/**
 * Shared measurement and alarm types
 */

// Telemetry data point (CPU usage, thermal, etc.)
export interface TelemetryDataPoint {
  timestamp: string;
  value: number;
}

export interface TelemetryCursor {
  created: string;
  timestamp: string;
}

// Categorized telemetry data
export interface TelemetryTypeData {
  /** The catalogue reading this series draws. */
  type: string;
  label?: string;
  category: string;
  unit?: string;
  valueType?: "number" | "boolean";
  data: TelemetryDataPoint[];
  cursor?: TelemetryCursor;
}
