# RADAR recovery

How monitors persist signed state checkpoints, replay missed telemetry from `log_seq` without gaps, and fence stale workers during failover.

## Signed runtime checkpoints

Each managed RADAR monitor persists a single recovery row in `radar_runtime_checkpoints`, keyed by `service_id` and cascade-deleted when the monitor is permanently erased (monitors launched with `limits.db_write_enabled = false` run statelessly without checkpoints).

A checkpoint snapshot bundles:

1. **`aberration-host` node keyframes:** deterministic binary state snapshots (`snapshot` / `restore`) of every WebAssembly and host-backed component instance in the `aberration.graph/1` pipeline.
2. **Telemetry log cursor (`log_position` and `log_watermark`):** the exact `telemetry.log_seq` committed up to that detector state.
3. **Alignment watermarks and coverage counters:** the highest accepted observation timestamp per bound reading (clearing partial unaligned frames on restore) plus cumulative coverage-gap history.

Every checkpoint is authenticated with HMAC-SHA256 (`RADAR_CHECKPOINT_SECRET`—mounted as a Swarm secret in production, where the public `.env.example` placeholder is rejected) binding `service_id`, the canonical configuration fingerprint and the runtime version fingerprint to the serialized bytes **before** deserialization:

- **Missing snapshot:** initializes a fresh graph starting from the latest `telemetry.log_seq`.
- **Configuration or runtime change:** sets the incompatible snapshot aside, keeps the monitor's UUID, warms up fresh state and logs the reason on the monitor's timeline.
- **Invalid or foreign HMAC signature:** fails startup immediately rather than deserializing untrusted bytes (unlike configuration or runtime changes, an authentication error is not set aside automatically). Keep `RADAR_CHECKPOINT_SECRET` stable across worker replacements; rotating it invalidates existing snapshots and prevents checkpointed monitors from restarting until you follow a planned recovery/recalibration procedure.

## Gap-free catch-up from the telemetry log

Monitors never subscribe directly to MQTT brokers. Because `core` assigns `telemetry.log_seq` under a commit-order lock, row positions become visible strictly in order:

- **Checkpoint cadence:** RADAR writes a checkpoint on startup, at lifecycle phase transitions, on coverage-gap transitions, every `RADAR_CHECKPOINT_INTERVAL` scored observations, at least every `RADAR_CHECKPOINT_MAX_INTERVAL_SECONDS` (`30 s`), and after halting its log reader during graceful shutdown. Pending `monitoring_evidence` and `anomalies` rows commit atomically in the same transaction as the checkpoint. If checkpoint writes fail continuously past `RADAR_CHECKPOINT_TIMEOUT_SECONDS` (`30 s`), the worker pauses graph advancement rather than running unboundedly without durability.
- **Deterministic backlog replay:** after a container restart, crash or node failover, the replacement child restores the last committed snapshot and polls `telemetry` (`500` rows per batch) for all observations with `log_seq > checkpoint.log_position`. While catching up, `LogClock` advances by each row's recorded `received_at` timestamp so staleness and cadence windows behave identically to live operation; once caught up (polling every `0.5 s`), `LogClock` switches to wall-clock time so newly silent sensors are flagged promptly.
- **Idempotent evidence writes:** deterministic primary keys on `monitoring_evidence` (`(service_id, timestamp, sequence_number)`) and `anomalies` (`(service_id, timestamp, readings_key)`) ensure that replaying rows after an abrupt crash never duplicates evidence or alert emails. No node-local worker volumes are required—all recovery state lives in PostgreSQL.

## Signature fencing and thread isolation

- **Split-brain write fencing:** every checkpoint `UPSERT` and evidence batch transaction locks the monitor's `radar_runtime_checkpoints` row and verifies that the stored HMAC signature still matches the signature this worker last loaded or wrote. The moment a replacement worker commits a newer checkpoint, any lingering predecessor receives `CheckpointOwnershipLost`, drops queued writes and exits immediately.
- **Non-blocking health heartbeats:** operational status heartbeats check signature ownership without taking a blocking row lock, and run on the child's second PostgreSQL connection alongside a dedicated model/host thread—so a slow inference call or blocked evidence transaction never prevents the health monitor from reporting a stall.

## Fatal component failures and quarantine

If `aberration-host` reports an unrecoverable runtime failure (such as a component panic, invalid port value, non-finite output or fuel/memory trap on a live tick), the worker immediately quarantines execution:

1. No further ticks are sent to `aberration-host` and **no shutdown checkpoint is exported**, preserving the last known-good signed snapshot in `radar_runtime_checkpoints` for post-mortem inspection.
2. The worker records terminal `failed` status under its checkpoint ownership fence (retrying every `RADAR_FATAL_PERSIST_RETRY_SECONDS`, default `5 s`, if PostgreSQL is temporarily unreachable) so stale crashed generations are never re-admitted in an endless loop.
3. Operators can inspect the failing node, tick and error message on the monitor's **Overview** tab, fix or replace the graph in Composer, and start a fresh monitor generation.
