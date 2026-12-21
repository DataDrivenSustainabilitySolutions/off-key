import type { ChartEvidence } from "./api.generated";
export type {
  ChartEvidence,
  DetectorInputs,
  DetectorResult,
  ForecastEvidence,
  IssuedForecast,
  TrackerResult,
} from "./api.generated";

/**
 * Types for monitoring and anomaly detection
 */

import type { MonitorOrigin } from "./pipelines.generated";

type MonitoringStrategy = 'static_baseline' | 'adaptive_stream' | 'component_graph';

type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };

// Active monitoring service
export type OperationalStage =
  | 'starting'
  | 'waiting_for_data'
  | 'collecting_training'
  | 'collecting_calibration'
  | 'training'
  | 'operational'
  | 'degraded'
  | 'failed'
  | 'stopped';

interface OperationalProgress {
  current: number;
  target: number;
}

interface MonitoringCoverage {
  delivery: 'best_effort';
  has_gaps: boolean;
  received_message_count: number;
  dropped_message_count: number;
  dropped_by_reason: Record<string, number>;
  possible_gap_count: number;
  last_gap_at?: string | null;
  last_gap_reason?: string | null;
}

interface MonitoringActivity {
  /** How old each reading's value may be before it counts as stale, by catalogue id. */
  stale_after_seconds: Record<string, number>;
  last_input_at?: string | null;
  last_processed_at?: string | null;
  last_inference_at?: string | null;
  last_persisted_at?: string | null;
  /** Readings the monitor has not received, by catalogue id. */
  missing_reading_ids: string[];
  /** Readings whose latest value is older than their limit, by catalogue id. */
  stale_reading_ids: string[];
  inputs_stalled: boolean;
  inference_stalled: boolean;
  persistence_stalled: boolean;
}

interface OperationalStatus {
  stage: OperationalStage;
  detail?: string | null;
  progress?: OperationalProgress | null;
  message_count: number;
  processed_message_count: number;
  last_alignment_status?: string | null;
  error?: string | null;
  updated_at?: string | null;
  is_stale: boolean;
  coverage?: MonitoringCoverage;
  activity?: MonitoringActivity;
}

export interface ActiveService {
  id: string;
  display_name?: string | null;
  /** Catalogue readings the monitor watches, resolved by the server. */
  reading_ids: string[];
  /** True while the monitor should run; false once it is stopped. */
  active: boolean;
  operational_status: OperationalStatus;
  /** A shadow service records the alarms it would raise and raises none. */
  shadow?: boolean;
  monitoring_strategy?: MonitoringStrategy | null;
  model_type?: string;
  created_at?: string;
  /** Who started the monitor and why; monitors started before this was recorded have none. */
  origin?: MonitorOrigin | null;
  /** Alarms the monitor raised in the last 24 hours. */
  alarms_24h?: number;
  /** When the monitor last raised an alarm; null when none in the last 30 days. */
  last_alarm_at?: string | null;
  /** When a stopped or deleted monitor's last run ended; its results and alarms stay until erased. */
  ended_at?: string | null;
}

export type MartingaleBettingFunction =
  | 'power'
  | 'simple_mixture'
  | 'simple_jumper';

export type MartingaleAlarmStatistic =
  | 'martingale'
  | 'restarted_martingale'
  | 'cusum'
  | 'shiryaev_roberts';

export type MonitoringEvidenceCursor = Pick<
  ChartEvidence,
  'created' | 'timestamp' | 'monitor_id' | 'sequence_number'
>;
