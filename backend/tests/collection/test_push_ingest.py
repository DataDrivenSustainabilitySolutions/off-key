"""Unit tests for PushIngestGate backpressure, body limits, and PushIngestService."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_api_gateway.api.v1.ingest import _parse_push_body
from off_key_core.db.ingest import IngestToken
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_core.schemas.system_collection import SystemCollectionDefinition
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.errors import (
    BackpressureError,
    PayloadTooLargeError,
    ValidationError,
)
from off_key_domain.services.catalogue.system_collection import SystemCollectionService
from off_key_domain.services.collection.push_ingest import (
    PushIngestGate,
    PushIngestService,
)
from off_key_domain.services.collection.push_samples import (
    PushSample,
    RejectedPushSample,
    parse_push_item,
)
from off_key_domain.services.collection.sink import TelemetryCommitResult
from prometheus_client import REGISTRY
from sqlalchemy.exc import OperationalError


def counted(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.mark.asyncio
async def test_push_ingest_gate_fails_fast_with_backpressure_when_saturated():
    gate = PushIngestGate(max_inflight=1, acquire_timeout=0.05)

    async with gate.slot():
        with pytest.raises(BackpressureError) as exc_info:
            async with gate.slot():
                pass
    assert exc_info.value.retry_after == 5


def test_parse_push_body_supports_json_object_array_and_ndjson():
    samples, key = _parse_push_body(
        b'{"samples":[{"metric":"temp","value":21.5}],"idempotency_key":"k1"}',
        "application/json",
        header_idempotency_key=None,
    )
    assert samples == [PushSample(None, "temp", 21.5, True)]
    assert key == "k1"

    # Header takes precedence over body key
    _, key2 = _parse_push_body(
        b'{"samples":[],"idempotency_key":"body-k"}',
        "application/json; charset=utf-8",
        header_idempotency_key="hdr-k",
    )
    assert key2 == "hdr-k"

    ndjson_samples, ndjson_key = _parse_push_body(
        b'{"metric":"a","value":1}\n\n{"metric":"b","value":2}\n',
        "application/x-ndjson",
        header_idempotency_key="nd-1",
    )
    assert ndjson_samples == [
        PushSample(None, "a", 1, True),
        PushSample(None, "b", 2, True),
    ]
    assert ndjson_key == "nd-1"

    with pytest.raises(ValidationError):
        _parse_push_body(b"hello", "text/plain", header_idempotency_key=None)


def test_pushed_json_cannot_set_internal_sample_fields():
    """Only OTLP builds series keys, and only the server decides rejections."""
    item = parse_push_item(
        {
            "metric": "temp",
            "service_name": "edge",
            "value": 1.0,
            "otlp_series_key": "other-service/host-b/temp",
            "_rejection_reason": "recording_disabled",
        }
    )
    assert item == PushSample(None, "edge/temp", 1.0, True)
    assert parse_push_item({"reading_id": "  ", "value": 1}) == RejectedPushSample(
        "invalid_reading_id"
    )
    assert parse_push_item([1, 2]) == RejectedPushSample("invalid_sample")
    assert parse_push_item({"value": 1}) == RejectedPushSample(
        "missing_reading_or_metric"
    )
    assert parse_push_item({"reading_id": "r1"}) == PushSample("r1", None, None, False)


@pytest.mark.asyncio
async def test_push_ingest_enforces_batch_cap_recording_policy_and_source_scope(
    monkeypatch,
):
    doc = SystemDocument(
        connections=[
            SystemConnection(id="push-a", label="Push A", protocol="push"),
            SystemConnection(id="push-b", label="Push B", protocol="push"),
        ],
        streams=[
            SystemStream(
                id="r-active",
                label="Temp",
                connection_id="push-a",
                topic="sensor/temp",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-paused",
                label="Paused",
                connection_id="push-a",
                topic="sensor/paused",
                policy=CollectionPolicy(mode="off"),
            ),
            SystemStream(
                id="r-other",
                label="Other Source",
                connection_id="push-b",
                topic="sensor/other",
                policy=CollectionPolicy(mode="original"),
            ),
        ],
    )
    definition = SystemCollectionService.project(
        doc, SystemCollectionDefinition(document=SystemDocument(), bindings={})
    )
    # Materialize explicit stream policies onto projected definition.
    for stream in definition.document.streams:
        if stream.id in {"r-active", "r-other"}:
            stream.policy = CollectionPolicy(mode="original")
        else:
            stream.policy = CollectionPolicy(mode="off")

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

    committed = []

    async def _fake_write(session, samples):
        committed.extend(samples)
        return TelemetryCommitResult(
            inserted=len(samples), deduplicated=0, state_rows=len(samples)
        )

    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.TelemetrySink.write_in_transaction",
        _fake_write,
    )

    session = MagicMock()
    session.get_bind.return_value = None
    session.commit = AsyncMock()
    session.rollback = AsyncMock()

    token = IngestToken(
        id="tok-1",
        connection_id="push-a",
        name="Edge",
        token_hash="h",
        token_hint="1234",
        created_at=datetime.now(UTC),
    )

    settings = SystemLiveSettings(PUSH_INGEST_MAX_BATCH_SIZE=10)
    service = PushIngestService(session, settings=settings)

    # Batch size cap returns PayloadTooLargeError (413)
    with pytest.raises(PayloadTooLargeError):
        await service.ingest_batch(token, [PushSample(None, "x", 1, True)] * 11)

    ts = datetime.now(UTC).replace(microsecond=0).isoformat()
    accepted = counted("aberration_push_samples_total", outcome="accepted")
    rejected = counted("aberration_push_samples_total", outcome="rejected")
    result = await service.ingest_batch(
        token,
        [
            PushSample(None, "sensor/temp", 23.4, True, ts),
            PushSample("r-paused", None, 1.0, True, ts),
            PushSample("r-other", None, 9.9, True, ts),
            PushSample(None, "sensor/temp", "not-a-number", True, ts),
        ],
    )

    assert result.accepted == 1
    assert result.deduplicated == 0
    assert result.rejected == 3
    assert [e.reason for e in result.errors] == [
        "recording_disabled",
        "unknown_reading",
        "invalid_value",
    ]
    assert counted("aberration_push_samples_total", outcome="accepted") == accepted + 1
    assert counted("aberration_push_samples_total", outcome="rejected") == rejected + 3
    assert [(sample.reading_id, sample.value) for sample in committed] == [
        ("r-active", 23.4)
    ]
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_push_ingest_translates_db_outage_to_503_backpressure(monkeypatch):
    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.require_application_writes",
        AsyncMock(side_effect=OperationalError("SELECT 1", {}, Exception("conn down"))),
    )
    session = MagicMock()
    session.rollback = AsyncMock()
    token = IngestToken(
        id="tok-1",
        connection_id="push-a",
        name="Edge",
        token_hash="h",
        token_hint="1234",
        created_at=datetime.now(UTC),
    )
    service = PushIngestService(session)
    refused = counted("aberration_push_batches_refused_total", reason="database")
    with pytest.raises(BackpressureError) as exc_info:
        await service.ingest_batch(token, [PushSample(None, "x", 1, True)])
    assert exc_info.value.retry_after == 5
    assert exc_info.value.reason == "database"
    assert (
        counted("aberration_push_batches_refused_total", reason="database")
        == refused + 1
    )
    session.rollback.assert_awaited_once()
