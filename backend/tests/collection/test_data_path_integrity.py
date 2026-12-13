"""Data-path integrity: intake bounds, safe log pruning, duplicate-safe sink."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_core.db.ingest import IngestToken
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.collection_rules import (
    CollectionRuleEdit,
    CollectionRuleScope,
)
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_core.schemas.system_collection import SystemCollectionDefinition
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.errors import BackpressureError, ValidationError
from off_key_domain.services.catalogue.collection_rule_edits import apply_rule_edits
from off_key_domain.services.catalogue.system_collection import SystemCollectionService
from off_key_domain.services.collection.buffer import CollectionBuffer
from off_key_domain.services.collection.otlp import parse_otlp_metrics_json
from off_key_domain.services.collection.push_ingest import PushIngestService
from off_key_domain.services.collection.sink import TelemetryCommitResult
from off_key_mqtt_radar.coverage import CoverageTracker
from off_key_mqtt_radar.telemetry_log import LogClock, TelemetryLogReader


def _push_definition(mode: str = "original") -> SystemCollectionDefinition:
    doc = SystemDocument(
        connections=[
            SystemConnection(id="push-1", label="Edge Push", protocol="push"),
        ],
        streams=[
            SystemStream(
                id="r-temp",
                label="Temperature",
                connection_id="push-1",
                topic="sensor/temp",
                value_type="number",
            ),
            SystemStream(
                id="r-host-a",
                label="CPU host-a",
                connection_id="push-1",
                topic="api/host-a/cpu",
                value_type="number",
            ),
            SystemStream(
                id="r-host-b",
                label="CPU host-b",
                connection_id="push-1",
                topic="api/host-b/cpu",
                value_type="number",
            ),
            SystemStream(
                id="r-svc-cpu",
                label="CPU service",
                connection_id="push-1",
                topic="api/cpu",
                value_type="number",
            ),
            SystemStream(
                id="r-attr-a",
                label="Voltage phase A",
                connection_id="push-1",
                topic="api/host-a/voltage{phase=A}",
                value_type="number",
            ),
        ],
    )
    definition = SystemCollectionService.project(
        doc, SystemCollectionDefinition(document=SystemDocument(), bindings={})
    )
    for stream in definition.document.streams:
        stream.policy = CollectionPolicy(mode=mode, interval_seconds=60)  # type: ignore[arg-type]
    return definition


def test_push_source_rejects_sample_policy_at_configuration_time():
    """Push sources support only off and original; sample is declined at config time."""
    definition = _push_definition(mode="off")
    with pytest.raises(ValidationError, match="push"):
        apply_rule_edits(
            definition,
            [
                CollectionRuleEdit(
                    scope=CollectionRuleScope(kind="broker", connection_id="push-1"),
                    operation="set",
                    policy=CollectionPolicy(mode="sample", interval_seconds=60),
                )
            ],
        )


def test_system_collection_disabled_blocks_push_configuration():
    """Disabling SYSTEM_COLLECTION_ENABLED must block enabling push sources too."""
    definition = _push_definition(mode="original")
    original = SystemLiveSettings(SYSTEM_COLLECTION_ENABLED=False)
    from off_key_domain.services.catalogue import system_collection as sc_mod

    orig_getter = sc_mod.get_system_live_settings
    sc_mod.get_system_live_settings = lambda: original
    try:
        with pytest.raises(ValidationError, match="disabled"):
            SystemCollectionService._validate_access(definition)
    finally:
        sc_mod.get_system_live_settings = orig_getter


@pytest.mark.asyncio
async def test_push_ingest_rejects_when_collection_disabled():
    """Push intake enforces SYSTEM_COLLECTION_ENABLED=False before committing."""
    session = MagicMock()
    service = PushIngestService(
        session,
        settings=SystemLiveSettings(SYSTEM_COLLECTION_ENABLED=False),
    )
    token = IngestToken(
        id="tok-1",
        connection_id="push-1",
        name="t",
        token_hash="h",
        token_hint="1234",
    )
    with pytest.raises(BackpressureError, match="disabled"):
        await service.ingest_batch(token, [{"reading_id": "r-temp", "value": 21.0}])


@pytest.mark.asyncio
async def test_push_ingest_rejects_future_and_stale_timestamps_and_sample_mode(
    monkeypatch,
):
    """Push intake rejects timestamps outside intake bounds and sample mode."""
    definition = _push_definition(mode="original")

    class _FakeRuntime:
        catalog = definition

    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.require_application_writes",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.read_collection_runtime",
        AsyncMock(return_value=_FakeRuntime()),
    )
    sink_mock = AsyncMock(
        return_value=TelemetryCommitResult(inserted=1, deduplicated=0, state_rows=1)
    )
    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.TelemetrySink.write_in_transaction",
        sink_mock,
    )

    session = MagicMock()
    session.get_bind = MagicMock(return_value=None)
    session.commit = AsyncMock()
    session.rollback = AsyncMock()

    service = PushIngestService(
        session,
        settings=SystemLiveSettings(
            SYSTEM_COLLECTION_ENABLED=True,
        ),
    )
    token = IngestToken(
        id="tok-1",
        connection_id="push-1",
        name="t",
        token_hash="h",
        token_hint="1234",
    )
    now = datetime.now(UTC)
    resp = await service.ingest_batch(
        token,
        [
            {
                "reading_id": "r-temp",
                "value": 10.0,
                "timestamp": (now + timedelta(hours=24)).isoformat(),
            },
            {
                "reading_id": "r-temp",
                "value": 11.0,
                "timestamp": (now - timedelta(hours=2)).isoformat(),
            },
            {
                "reading_id": "r-temp",
                "value": 12.0,
                "timestamp": (now - timedelta(minutes=10)).isoformat(),
            },
        ],
    )
    assert resp.accepted == 1
    assert resp.rejected == 2
    assert {err.reason for err in resp.errors} == {
        "timestamp_in_future",
        "timestamp_too_old",
    }

    # Pre-existing sample mode on a push stream must also be rejected explicitly.
    definition.document.streams[0].policy = CollectionPolicy(
        mode="sample", interval_seconds=60
    )
    sink_mock.reset_mock()
    sink_mock.return_value = TelemetryCommitResult(
        inserted=0, deduplicated=0, state_rows=0
    )
    resp2 = await service.ingest_batch(
        token,
        [{"reading_id": "r-temp", "value": 25.0, "timestamp": now.isoformat()}],
    )
    assert resp2.accepted == 0
    assert resp2.rejected == 1
    assert resp2.errors[0].reason == "unsupported_policy"


def test_pull_buffer_enforces_same_event_time_bounds():
    """Pull MQTT/HTTP buffer rejects event_time outside configured intake bounds."""
    doc = SystemDocument(
        connections=[
            SystemConnection(
                id="mqtt-1", label="MQTT", protocol="mqtt", host="broker.test"
            )
        ],
        streams=[
            SystemStream(
                id="r-1",
                label="Temp",
                connection_id="mqtt-1",
                topic="plant/temp",
                payload_pointer="/v",
                timestamp_pointer="/ts",
                value_type="number",
            )
        ],
    )
    definition = SystemCollectionService.project(
        doc, SystemCollectionDefinition(document=SystemDocument(), bindings={})
    )
    definition.document.streams[0].policy = CollectionPolicy(mode="original")
    buf = CollectionBuffer()
    buf.configure(definition)

    now = datetime.now(UTC)
    assert (
        buf.receive(
            "r-1",
            b'{"v": 21.0}',
            now,
            event_time=now + timedelta(hours=2),
        )
        is False
    )
    assert (
        buf.receive(
            "r-1",
            b'{"v": 21.0}',
            now,
            event_time=now - timedelta(hours=2),
        )
        is False
    )
    assert (
        buf.receive(
            "r-1",
            b'{"v": 21.0}',
            now,
            event_time=now - timedelta(minutes=5),
        )
        is True
    )
    assert buf.counters["timestamp_in_future"] == 1
    assert buf.counters["timestamp_too_old"] == 1


def test_otlp_disambiguates_hosts_attributes_and_enforces_sum_temporality():
    """OTLP maps hosts/attributes distinctly and rejects monotonic cumulative sums."""
    now_ns = str(int(datetime.now(UTC).timestamp() * 1_000_000_000))
    payload = {
        "resourceMetrics": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "api"}},
                        {"key": "host.name", "value": {"stringValue": "host-a"}},
                    ]
                },
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "cpu",
                                "gauge": {
                                    "dataPoints": [
                                        {"timeUnixNano": now_ns, "asDouble": 0.4}
                                    ]
                                },
                            },
                            {
                                "name": "voltage",
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": now_ns,
                                            "asDouble": 230.0,
                                            "attributes": [
                                                {
                                                    "key": "phase",
                                                    "value": {"stringValue": "A"},
                                                }
                                            ],
                                        }
                                    ]
                                },
                            },
                            {
                                "name": "requests",
                                "sum": {
                                    "aggregationTemporality": 1,  # DELTA
                                    "isMonotonic": True,
                                    "dataPoints": [
                                        {"timeUnixNano": now_ns, "asInt": "5"}
                                    ],
                                },
                            },
                            {
                                "name": "total_requests",
                                "sum": {
                                    "aggregationTemporality": 2,  # CUMULATIVE
                                    "isMonotonic": True,
                                    "dataPoints": [
                                        {"timeUnixNano": now_ns, "asInt": "999"}
                                    ],
                                },
                            },
                            {
                                "name": "latency",
                                "histogram": {"dataPoints": [{"timeUnixNano": now_ns}]},
                            },
                        ]
                    }
                ],
            },
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "api"}},
                        {"key": "host.name", "value": {"stringValue": "host-b"}},
                    ]
                },
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "cpu",
                                "gauge": {
                                    "dataPoints": [
                                        {"timeUnixNano": now_ns, "asDouble": 0.9}
                                    ]
                                },
                            }
                        ]
                    }
                ],
            },
        ]
    }
    samples = parse_otlp_metrics_json(payload, max_samples=100)
    by_metric = [
        (s.get("otlp_series_key"), s.get("_rejection_reason")) for s in samples
    ]
    assert ("api/host-a/cpu", None) in by_metric
    assert ("api/host-b/cpu", None) in by_metric
    assert ("api/host-a/voltage{phase=A}", None) in by_metric
    assert ("api/host-a/requests", None) in by_metric
    reasons = [r for _, r in by_metric if r is not None]
    assert "unsupported_sum_temporality" in reasons
    assert "unsupported_metric_type" in reasons


@pytest.mark.asyncio
async def test_otlp_unknown_host_does_not_conflate_into_service_level_reading(
    monkeypatch,
):
    """A host-c datapoint fails as unknown_reading rather than merging into api/cpu."""
    definition = _push_definition(mode="original")

    class _FakeRuntime:
        catalog = definition

    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.require_application_writes",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.read_collection_runtime",
        AsyncMock(return_value=_FakeRuntime()),
    )
    sink_mock = AsyncMock(
        return_value=TelemetryCommitResult(inserted=1, deduplicated=0, state_rows=1)
    )
    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.TelemetrySink.write_in_transaction",
        sink_mock,
    )
    session = MagicMock()
    session.get_bind = MagicMock(return_value=None)
    session.commit = AsyncMock()
    session.rollback = AsyncMock()

    service = PushIngestService(session, settings=SystemLiveSettings())
    token = IngestToken(
        id="tok-1",
        connection_id="push-1",
        name="t",
        token_hash="h",
        token_hint="1234",
    )
    now = datetime.now(UTC)
    resp = await service.ingest_batch(
        token,
        [
            {
                "metric": "cpu",
                "otlp_series_key": "api/host-a/cpu",
                "value": 0.4,
                "timestamp": now,
            },
            {
                "metric": "cpu",
                "otlp_series_key": "api/host-c/cpu",
                "value": 0.99,
                "timestamp": now,
            },
        ],
    )
    assert resp.accepted == 1
    assert resp.rejected == 1
    assert resp.errors[0].reason == "unknown_reading"


@pytest.mark.asyncio
async def test_radar_watermark_tracks_received_at_not_future_event_time():
    """Skewed event_time must not push RADAR's watermark ahead of server received_at."""
    reader = TelemetryLogReader(
        MagicMock(),
        ["r-1"],
        clock=LogClock(),
        coverage=CoverageTracker(),
    )
    seen = []

    async def handle(reading):
        seen.append(reading)

    reader.set_handler(handle)
    received = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
    skewed_event = received + timedelta(minutes=4)

    class _Row:
        log_seq = 10
        reading_id = "r-1"
        timestamp = skewed_event
        received_at = received
        value = 42.0
        value_bool = None
        value_text = None

    await reader._hand_over(_Row(), sample=True)
    assert reader.watermark_timestamp == received
