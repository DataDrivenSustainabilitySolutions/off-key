import type { ChartEvidence } from "./api.generated";
export type {
  ChartEvidence,
  DetectorInputs,
  DetectorResult,
  ForecastEvidence,
  IssuedForecast,
  MonitorSetup,
  TrackerResult,
} from "./api.generated";

/**
 * Types for monitoring and anomaly detection
 *
 * Replaces Record<string, any> usage in Monitoring.tsx
 */

import type { MonitorOrigin } from "./pipelines.generated";

// Parameter schema from the static model registry
export type MonitoringStrategy = 'static_baseline' | 'adaptive_stream';

type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };

interface ParameterSchema {
  type?: 'string' | 'number' | 'integer' | 'boolean' | 'array' | 'object' | 'null';
  description?: string;
  default?: JsonValue;
  minimum?: number;
  maximum?: number;
  enum?: JsonPrimitive[];
  anyOf?: ParameterSchema[];
  items?: ParameterSchema;
  prefixItems?: ParameterSchema[];
  minItems?: number;
  maxItems?: number;
  properties?: Record<string, ParameterSchema>;
  required?: string[];
  'x-aberrant-component-kind'?: string;
}

export interface ModelCapabilities {
  event_kind: string;
  feature_count: { minimum: number; maximum: number | null };
  score_kind: string;
  higher_is_more_anomalous: boolean | null;
  warmup: { minimum: number | null; unit: string };
  state: string;
  requires_unit_interval: boolean;
}

// Model definition from registry API
export interface ModelDefinition {
  fields?: import("../components/parameter-editor/types").FieldDescriptor[];
  parameters: {
    properties: Record<string, ParameterSchema>;
    required?: string[];
  };
  description?: string;
  name?: string;
  family?: string;
  strategy?: string;
  default_parameters?: Record<string, JsonValue>;
  catalog_id?: string | null;
  algorithm_family?: string | null;
  available?: boolean;
  default_capabilities?: ModelCapabilities | null;
}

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

export interface OperationalStatus {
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

/**
 * How long a reading's last value stays usable: `hold_intervals` of its own
 * learned interval, never less than `minimum_hold_seconds`.
 */
interface MonitorTiming {
  hold_intervals?: number;
  minimum_hold_seconds?: number;
  future_tolerance_seconds?: number;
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

interface MartingaleTrackerBase {
  tracker_id: string;
  alarm_statistic: MartingaleAlarmStatistic;
  threshold_config:
    | { mode: 'manual'; value: number }
    | { mode: 'automatic' };
}

interface PowerMartingaleTracker extends MartingaleTrackerBase {
  betting_function: 'power';
  epsilon: number;
}

interface SimpleMixtureMartingaleTracker extends MartingaleTrackerBase {
  betting_function: 'simple_mixture';
  epsilons?: number[] | null;
  n_grid: number;
  min_epsilon: number;
}

interface SimpleJumperMartingaleTracker extends MartingaleTrackerBase {
  betting_function: 'simple_jumper';
  jump: number;
}

export type MartingaleTrackerConfig =
  | PowerMartingaleTracker
  | SimpleMixtureMartingaleTracker
  | SimpleJumperMartingaleTracker;

interface StaticMartingaleConfig {
  trackers: MartingaleTrackerConfig[];
  automatic_threshold_calibration: {
    false_alarm_probability: number;
    horizon: number;
    simulation_count: number;
  };
}

interface StaticBaselineRequestConfig {
  strategy: 'static_baseline';
  model_type: string;
  model_params: Record<string, JsonValue>;
  training_window_size: number;
  calibration_window_size: number;
  conformal_strategy: 'split';
  martingale_config: StaticMartingaleConfig;
}

export type AdaptivePreprocessingStep =
  | { type: 'standard_scaler'; with_std: boolean }
  | { type: 'min_max_scaler'; feature_range: [number, number] }
  | {
      type: 'incremental_pca';
      n_components: number;
      warm_up: number;
      tol: number;
      forgetting_factor: number | null;
    }
  | { type: 'random_projection'; n_components: number; seed: number | null };

interface AdaptiveStreamRequestConfig {
  strategy: 'adaptive_stream';
  model_type: string;
  model_params: Record<string, JsonValue>;
  training_window_size: number;
  calibration_window_size: number;
  preprocessing_steps: AdaptivePreprocessingStep[];
  threshold_config: { mode: 'calibrated_quantile'; quantile: number };
}

/** A monitor set up on catalogue readings of one device or broker. */
interface MonitorSetupBase {
  display_name: string;
  reading_ids: string[];
  performance_config: MonitorTiming;
}

export interface StaticMonitorSetup extends MonitorSetupBase {
  monitoring: StaticBaselineRequestConfig;
}

export interface AdaptiveMonitorSetup extends MonitorSetupBase {
  monitoring: AdaptiveStreamRequestConfig;
}

export type MonitoringEvidenceCursor = Pick<
  ChartEvidence,
  'created' | 'timestamp' | 'monitor_id' | 'sequence_number'
>;

// Model parameters (cleaned for API submission)
