import type { MeasurementCursor } from "./api.generated";

export type {
  Alarm,
  AlarmDeletionPreview,
  AlarmDetail,
  AlarmPage,
  AlarmQuery,
  AlarmSelection,
  MeasurementCursor as TelemetryCursor,
} from "./api.generated";

/**
 * Shared measurement and alarm types
 */

export interface TelemetryDataPoint {
  timestamp: string;
  value: number;
}

export interface TelemetryTypeData {
  /** The catalogue reading this series draws. */
  type: string;
  label?: string;
  category: string;
  unit?: string;
  valueType?: "number" | "boolean";
  data: TelemetryDataPoint[];
  cursor?: MeasurementCursor;
}
