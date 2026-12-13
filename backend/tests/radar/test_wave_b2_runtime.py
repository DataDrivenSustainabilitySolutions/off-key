"""Wave B2 RADAR runtime unit tests: dual clocks, reorder buffer, discrete context."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from off_key_core.models.pipelines import execution_fingerprint
from off_key_core.schemas.pipelines import (
    BoundInput,
    InputSlot,
    PipelineDefinition,
    PipelineEdge,
    PipelineExecutionConfig,
    PipelineNode,
    PipelineSettings,
)
from off_key_core.schemas.radar import MonitorTiming
from off_key_mqtt_radar.config.config import AnomalyDetectionConfig
from off_key_mqtt_radar.coverage import CoverageTracker
from off_key_mqtt_radar.detector import StaticConformalDetectionService
from off_key_mqtt_radar.detector_handle import DetectorHandle
from off_key_mqtt_radar.feature_validation import TelemetryFeatureValidator
from off_key_mqtt_radar.memory import MemoryManager
from off_key_mqtt_radar.message_processor import MessageProcessor
from off_key_mqtt_radar.models import Reading
from off_key_mqtt_radar.telemetry_log import (
    EventTimeReorderBuffer,
    LogClock,
    TelemetryLogReader,
)


def _reading(
    seq: int,
    event_offset: float,
    receipt_offset: float | None = None,
    *,
    value: float | bool | str = 1.0,
    reading_id: str = "r-power",
) -> Reading:
    base = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    event_at = base + timedelta(seconds=event_offset)
    received_at = base + timedelta(
        seconds=event_offset if receipt_offset is None else receipt_offset
    )
    return Reading(
        reading_id=reading_id,
        value=value,
        received_at=received_at,
        received_monotonic=received_at.timestamp(),
        event_at=event_at,
        log_seq=seq,
    )


def test_reorder_buffer_orders_by_event_time_drops_late_and_flushes_on_idle():
    buf = EventTimeReorderBuffer(window_seconds=10.0, max_size=8)

    # Out-of-order arrivals within 10s window: t=12, t=10, t=15
    assert buf.push(_reading(1, 12.0, 20.0), 20.0) is True
    assert buf.push(_reading(2, 10.0, 21.0), 21.0) is True
    assert buf.push(_reading(3, 15.0, 22.0), 22.0) is True
    assert buf.pop_ready(receipt_now=22.0) == []
    assert buf.min_buffered_log_seq() == 1

    # Event at t=21 advances cutoff to 11.0 -> t=10 (seq 2) flushes first
    assert buf.push(_reading(4, 21.0, 23.0), 23.0) is True
    flushed = buf.pop_ready(receipt_now=23.0)
    assert [(r.log_seq, r.effective_event_at.second) for r in flushed] == [(2, 10)]

    # Late event with t=9 (< emitted watermark t=10) is rejected
    assert buf.push(_reading(5, 9.0, 24.0), 24.0) is False

    # Idle receipt clock jumps past window -> remaining items flush in event_at order
    idle_flushed = buf.pop_ready(receipt_now=40.0)
    assert [(r.log_seq, r.effective_event_at.second) for r in idle_flushed] == [
        (1, 12),
        (3, 15),
        (4, 21),
    ]
    assert buf.empty


@pytest.mark.asyncio
async def test_log_reader_dual_clocks_idle_watermark_and_safe_position():
    clock = LogClock()
    coverage = CoverageTracker()
    reader = TelemetryLogReader(
        session_factory=None,  # type: ignore[arg-type]
        readings=["r-power"],
        clock=clock,
        coverage=coverage,
        out_of_order_seconds=5.0,
    )
    reader.cursor = reader.position = 10
    emitted: list[Reading] = []

    async def handle(item: Reading) -> None:
        emitted.append(item)
        if item.log_seq is not None:
            reader.record_processed(item.log_seq, item.effective_event_at)

    reader.set_handler(handle)

    base = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    row_11 = SimpleNamespace(
        log_seq=11,
        reading_id="r-power",
        timestamp=base + timedelta(seconds=10),
        received_at=base + timedelta(seconds=100),
        value=1.0,
        value_bool=None,
        value_text=None,
    )
    row_12 = SimpleNamespace(
        log_seq=12,
        reading_id="r-power",
        timestamp=base + timedelta(seconds=8),
        received_at=base + timedelta(seconds=101),
        value=2.0,
        value_bool=None,
        value_text=None,
    )

    await reader._hand_over(row_11)
    await reader._hand_over(row_12)

    # Receipt clock followed received_at (101s), NOT event_at (10s)
    assert clock() == (base + timedelta(seconds=101)).timestamp()
    # Both rows are buffered -> crash-safe checkpoint stays at 10 (min_seq - 1)
    assert reader.processed_position() == 10
    assert emitted == []

    # Idle advance does NOT jump chunk-exclusion watermark to wall clock
    saved_watermark = reader.watermark_timestamp
    await reader._advance_idle_clock((base + timedelta(seconds=103)).timestamp())
    assert reader.watermark_timestamp == saved_watermark
    assert emitted == []

    # Once idle receipt time exceeds window, buffered items deliver in event_at order
    await reader._advance_idle_clock((base + timedelta(seconds=107)).timestamp())
    assert [r.log_seq for r in emitted] == [12, 11]
    assert reader.processed_position() == 12
    assert reader.processed_watermark() == base + timedelta(seconds=10)

    # A late row arriving after emitted watermark=10s is dropped as late_event
    row_13 = SimpleNamespace(
        log_seq=13,
        reading_id="r-power",
        timestamp=base + timedelta(seconds=5),
        received_at=base + timedelta(seconds=108),
        value=3.0,
        value_bool=None,
        value_text=None,
    )
    await reader._hand_over(row_13)
    assert coverage.snapshot().dropped_by_reason.get("late_event") == 1
    assert reader.processed_position() == 13


def test_end_to_end_radar_discrete_gate_and_default_held_alignment():
    definition = PipelineDefinition(
        input_slots=[
            InputSlot(id="power", label="Power", value_type="number"),
            InputSlot(id="mode", label="Mode", value_type="text"),
            InputSlot(id="enabled", label="Enabled", value_type="boolean"),
        ],
        nodes=[
            PipelineNode(id="input", kind="source", component="source.aligned"),
            PipelineNode(
                id="gate",
                kind="transform",
                component="prepare.gate",
                params={"condition": 'mode == "running" and enabled'},
            ),
            PipelineNode(
                id="model",
                kind="detector",
                component="detector:pyod_iforest",
                params={"n_estimators": 10, "contamination": 0.1, "random_state": 42},
            ),
            PipelineNode(
                id="calibrate",
                kind="calibration",
                component="calibrate.fixed_split",
            ),
            PipelineNode(
                id="policy",
                kind="policy",
                component="policy.martingale",
                params={
                    "trackers": [
                        {
                            "tracker_id": "primary",
                            "alarm_statistic": "restarted_martingale",
                            "threshold_config": {"mode": "manual", "value": 100.0},
                            "betting_function": "power",
                            "epsilon": 0.5,
                        }
                    ]
                },
            ),
            PipelineNode(id="output", kind="output", component="output.evidence"),
        ],
        edges=[
            PipelineEdge(source="input", target="gate"),
            PipelineEdge(source="gate", target="model"),
            PipelineEdge(source="model", target="calibrate"),
            PipelineEdge(source="calibrate", target="policy"),
            PipelineEdge(source="policy", target="output"),
        ],
        settings=PipelineSettings(training_window_size=20, calibration_window_size=5),
    )
    bindings = [
        BoundInput(
            slot_id="power",
            reading_id="r-power",
            entity_id="dev-1",
            accepted_topic="telemetry/dev-1/power",
            input_key="power",
            value_type="number",
        ),
        BoundInput(
            slot_id="mode",
            reading_id="r-mode",
            entity_id="dev-1",
            accepted_topic="telemetry/dev-1/mode",
            input_key="mode",
            value_type="text",
        ),
        BoundInput(
            slot_id="enabled",
            reading_id="r-enabled",
            entity_id="dev-1",
            accepted_topic="telemetry/dev-1/enabled",
            input_key="enabled",
            value_type="boolean",
        ),
    ]
    execution = PipelineExecutionConfig(
        definition=definition,
        bindings=bindings,
        revision_id="rev-1",
        run_id="run-1",
        fingerprint=execution_fingerprint(definition, bindings),
    )
    config = AnomalyDetectionConfig(pipeline=execution)
    service = StaticConformalDetectionService(config)
    handle = DetectorHandle(service)

    clock = LogClock()
    coverage = CoverageTracker()
    processor = MessageProcessor(
        detector=handle,
        feature_validator=TelemetryFeatureValidator(),
        memory_manager=MemoryManager(max_memory_mb=256),
        inputs=bindings,
        timing=MonitorTiming(minimum_hold_seconds=10.0),
        coverage=coverage,
        clock=clock,
        monotonic=clock,
    )

    base = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    def send(
        reading_id: str, value: float | bool | str, event_sec: float, receipt_sec: float
    ):
        event_at = base + timedelta(seconds=event_sec)
        received_at = base + timedelta(seconds=receipt_sec)
        clock.advance(received_at.timestamp())
        return processor.process(
            Reading(
                reading_id=reading_id,
                value=value,
                received_at=received_at,
                received_monotonic=clock(),
                event_at=event_at,
                sample=True,
            )
        )

    # Seed discrete states once at t=0: idle + enabled=True
    assert send("r-mode", "idle", 0.0, 0.0) is None
    assert send("r-enabled", True, 0.0, 0.0) is None
    # Power arrives while mode == "idle" -> Gate holds it back
    held_result = send("r-power", 10.0, 1.0, 1.0)
    assert held_result is not None
    assert service.prepare is not None
    assert service.prepare.held_back == 1

    # Switch mode to "running" once; then send 20 power readings spaced 60s apart
    # (> minimum_hold_seconds=10s) WITHOUT resending mode/enabled — proves discrete
    # inputs default to held so no stale_reading drops occur!
    send("r-mode", "running", 2.0, 2.0)
    for idx in range(1, 21):
        t = 60.0 * idx
        res = send("r-power", 10.0 + (idx % 3) * 0.2, t, t + 1.0)
        assert res is not None

    assert coverage.snapshot().dropped_by_reason == {}
    assert service.diagnostics.errors == 0
    assert service.prepare.accepted == 21
    assert service.prepare.held_back == 1
