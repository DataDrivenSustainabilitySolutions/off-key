"""Wave B2 unit tests: event-time parsing, pull/push separation, discrete streams."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_core.db.ingest import IngestToken
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_core.utils.timestamps import parse_event_timestamp
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.services.catalogue.system_collection import SystemCollectionService
from off_key_domain.services.collection.buffer import Observation
from off_key_domain.services.collection.collector import SystemCollector
from off_key_domain.services.collection.push_ingest import (
    PushIngestService,
)
from off_key_domain.services.collection.sink import TelemetryCommitResult


def test_parse_event_timestamp_accepts_iso_and_unix_epochs():
    iso = parse_event_timestamp("2026-12-10T12:34:56.789Z")
    assert iso == datetime(2026, 12, 10, 12, 34, 56, 789000, tzinfo=UTC)

    offset = parse_event_timestamp("2026-12-10T14:34:56+02:00")
    assert offset == datetime(2026, 12, 10, 12, 34, 56, tzinfo=UTC)

    naive = parse_event_timestamp("2026-12-10T12:34:56")
    assert naive == datetime(2026, 12, 10, 12, 34, 56, tzinfo=UTC)

    expected = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    epoch_s = expected.timestamp()
    assert parse_event_timestamp(epoch_s) == expected
    assert parse_event_timestamp(int(epoch_s * 1_000)) == expected
    assert parse_event_timestamp(int(epoch_s * 1_000_000)) == expected
    assert parse_event_timestamp(int(epoch_s * 1_000_000_000)) == expected
    assert parse_event_timestamp(str(int(epoch_s * 1_000))) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        True,
        False,
        "",
        "   ",
        "not-a-date",
        float("nan"),
        float("inf"),
        float("-inf"),
        -100.0,
        "1969-12-31T23:59:59Z",
        "2201-01-01T00:00:00Z",
        {"ts": 1},
        [1700000000],
    ],
)
def test_parse_event_timestamp_rejects_invalid_values(raw):
    with pytest.raises((ValueError, OverflowError, OSError)):
        parse_event_timestamp(raw)


def _project(doc: SystemDocument):
    from off_key_core.schemas.system_collection import SystemCollectionDefinition

    by_id = {stream.id: stream.policy for stream in doc.streams}
    protocols = {conn.id: conn.protocol for conn in doc.connections}
    definition = SystemCollectionService.project(
        doc,
        SystemCollectionDefinition(document=SystemDocument(), bindings={}),
    )
    for stream in definition.document.streams:
        explicit = by_id.get(stream.id)
        if explicit is not None and explicit.mode != "off":
            stream.policy = explicit
        elif protocols.get(stream.connection_id) == "http":
            stream.policy = CollectionPolicy(mode="sample", interval_seconds=1)
        else:
            stream.policy = CollectionPolicy(mode="original")
    return definition


def test_system_document_allows_timestamp_pointer_on_mqtt_and_http_only():
    doc = SystemDocument(
        connections=[
            SystemConnection(
                id="mqtt-1", label="MQTT", protocol="mqtt", host="broker.local"
            ),
            SystemConnection(
                id="http-1",
                label="HTTP",
                protocol="http",
                host="api.example.com",
            ),
        ],
        streams=[
            SystemStream(
                id="r-mqtt",
                label="Power",
                connection_id="mqtt-1",
                topic="site/power",
                payload_pointer="/kw",
                timestamp_pointer="/ts",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-http",
                label="Temp",
                connection_id="http-1",
                topic="/v1/status",
                payload_pointer="/temp",
                timestamp_pointer="/measured_at",
                policy=CollectionPolicy(mode="original"),
            ),
        ],
    )
    assert len(doc.streams) == 2

    with pytest.raises(ValueError, match="timestamp_pointer"):
        SystemDocument(
            connections=[
                SystemConnection(id="push-1", label="Push", protocol="push"),
            ],
            streams=[
                SystemStream(
                    id="r-push",
                    label="Push Power",
                    connection_id="push-1",
                    topic="power",
                    timestamp_pointer="/ts",
                    policy=CollectionPolicy(mode="original"),
                ),
            ],
        )


def test_observation_to_write_item_persists_discrete_columns_and_distinct_times():
    doc = SystemDocument(
        connections=[
            SystemConnection(
                id="mqtt-1", label="MQTT", protocol="mqtt", host="broker.local"
            ),
        ],
        streams=[
            SystemStream(
                id="r-num",
                label="Power",
                connection_id="mqtt-1",
                topic="site/power",
                value_type="number",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-bool",
                label="Running",
                connection_id="mqtt-1",
                topic="site/running",
                value_type="boolean",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-text",
                label="Mode",
                connection_id="mqtt-1",
                topic="site/mode",
                value_type="text",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-ident",
                label="Batch",
                connection_id="mqtt-1",
                topic="site/batch",
                value_type="identifier",
                policy=CollectionPolicy(mode="original"),
            ),
        ],
    )
    definition = _project(doc)
    streams = {s.definition.id: s for s in definition.streams()}
    event_at = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
    received_at = datetime(2026, 12, 10, 10, 0, 12, tzinfo=UTC)

    num_item = Observation(
        streams["r-num"], 42.5, received_at, False, event_time=event_at
    ).to_write_item()
    assert num_item.telemetry is not None
    assert num_item.telemetry.timestamp == event_at
    assert num_item.telemetry.received_at == received_at
    assert num_item.telemetry.value == 42.5
    assert num_item.telemetry.value_bool is None
    assert num_item.telemetry.value_text is None
    assert num_item.state.event_time == event_at
    assert num_item.state.received_at == received_at

    bool_item = Observation(
        streams["r-bool"], True, received_at, False, event_time=event_at
    ).to_write_item()
    assert bool_item.telemetry is not None
    assert bool_item.telemetry.value is None
    assert bool_item.telemetry.value_bool is True
    assert bool_item.telemetry.value_text is None
    assert bool_item.telemetry.timestamp == event_at
    assert bool_item.telemetry.received_at == received_at

    text_item = Observation(
        streams["r-text"], "charging", received_at, False, event_time=event_at
    ).to_write_item()
    assert text_item.telemetry is not None
    assert text_item.telemetry.value is None
    assert text_item.telemetry.value_bool is None
    assert text_item.telemetry.value_text == "charging"

    ident_item = Observation(
        streams["r-ident"], "lot-42", received_at, False, event_time=event_at
    ).to_write_item()
    assert ident_item.telemetry is not None
    assert ident_item.telemetry.value_text == "lot-42"


def test_collector_mqtt_and_http_timestamp_pointer_and_dedup():
    doc = SystemDocument(
        connections=[
            SystemConnection(
                id="mqtt-1", label="MQTT", protocol="mqtt", host="broker.local"
            ),
            SystemConnection(
                id="http-1",
                label="HTTP",
                protocol="http",
                host="api.example.com",
            ),
        ],
        streams=[
            SystemStream(
                id="r-mqtt",
                label="MQTT Power",
                connection_id="mqtt-1",
                topic="site/power",
                payload_pointer="/kw",
                timestamp_pointer="/ts",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-http",
                label="HTTP Power",
                connection_id="http-1",
                topic="/metrics",
                payload_pointer="/kw",
                timestamp_pointer="/ts",
                policy=CollectionPolicy(mode="sample", interval_seconds=1),
            ),
        ],
    )
    definition = _project(doc)
    collector = SystemCollector(
        settings=SystemLiveSettings(),
        session_factory=MagicMock(),
    )
    collector._configure_sources(definition)
    gen = definition.generation
    mqtt_attempt = object()
    http_attempt = object()
    collector.attempts["mqtt-1"] = mqtt_attempt
    collector.attempts["http-1"] = http_attempt

    event_time = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    payload = (
        f'{{"kw": 12.5, "ts": "{event_time.isoformat().replace("+00:00", "Z")}"}}'
    ).encode()

    # MQTT with valid timestamp_pointer: parses event_time without deduplicating
    collector._receive(gen, "mqtt-1", "site/power", payload, False, mqtt_attempt)
    collector._receive(gen, "mqtt-1", "site/power", payload, False, mqtt_attempt)
    batch = [obs.to_write_item() for obs in collector.buffer.take(limit=10)]
    assert len(batch) == 2
    assert batch[0].telemetry is not None
    assert batch[0].telemetry.timestamp == event_time
    assert batch[0].telemetry.received_at > event_time
    assert batch[1].telemetry is not None
    assert batch[1].telemetry.timestamp == event_time
    assert batch[1].telemetry.received_at > batch[0].telemetry.received_at

    # MQTT with unparseable timestamp_pointer falls back to received_at + counter
    bad_payload = b'{"kw": 14.0, "ts": "garbage"}'
    collector._receive(gen, "mqtt-1", "site/power", bad_payload, False, mqtt_attempt)
    bad_batch = [obs.to_write_item() for obs in collector.buffer.take(limit=10)]
    assert len(bad_batch) == 1
    assert bad_batch[0].telemetry is not None
    assert bad_batch[0].telemetry.timestamp == bad_batch[0].telemetry.received_at
    assert collector.buffer.counters["invalid_event_timestamp"] == 1

    # HTTP with timestamp_pointer parses event_time AND deduplicates after commit
    collector._receive(gen, "http-1", "/metrics", payload, False, http_attempt)
    http_batch = [
        obs.to_write_item() for obs in collector.buffer.take(now=1e12, limit=10)
    ]
    assert len(http_batch) == 1
    assert http_batch[0].telemetry is not None
    assert http_batch[0].telemetry.timestamp == event_time
    assert http_batch[0].telemetry.received_at > event_time
    assert http_batch[0].stamp_token is not None
    collector._on_committed(http_batch)

    # Polling the exact same unchanged HTTP timestamp is deduplicated
    collector._receive(gen, "http-1", "/metrics", payload, False, http_attempt)
    assert collector.buffer.take(now=1e12, limit=10) == []


@pytest.mark.asyncio
async def test_push_ingest_writes_discrete_values_and_distinct_received_at(monkeypatch):
    doc = SystemDocument(
        connections=[
            SystemConnection(id="push-1", label="Push", protocol="push"),
        ],
        streams=[
            SystemStream(
                id="r-power",
                label="Power",
                connection_id="push-1",
                topic="power",
                value_type="number",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-door",
                label="Door Open",
                connection_id="push-1",
                topic="door_open",
                value_type="boolean",
                policy=CollectionPolicy(mode="original"),
            ),
            SystemStream(
                id="r-mode",
                label="Mode",
                connection_id="push-1",
                topic="mode",
                value_type="text",
                policy=CollectionPolicy(mode="original"),
            ),
        ],
    )
    definition = _project(doc)

    class _FakeRuntime:
        catalog = definition

    committed_telemetry = []
    committed_state = []

    async def fake_write(session, telemetry_rows, state_rows):
        committed_telemetry.extend(telemetry_rows)
        committed_state.extend(state_rows)
        return TelemetryCommitResult(
            inserted=len(telemetry_rows),
            deduplicated=0,
            state_rows=len(state_rows),
        )

    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.require_application_writes",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.read_collection_runtime",
        AsyncMock(return_value=_FakeRuntime()),
    )
    monkeypatch.setattr(
        "off_key_domain.services.collection.push_ingest.TelemetrySink.write_in_transaction",
        fake_write,
    )

    session = MagicMock()
    session.get_bind.return_value = None
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    token = IngestToken(
        id="tok-1",
        connection_id="push-1",
        name="Edge",
        token_hash="h",
        token_hint="1234",
        created_at=datetime.now(UTC),
    )
    service = PushIngestService(session, settings=SystemLiveSettings())

    event_time = (datetime.now(UTC) - timedelta(minutes=2)).replace(microsecond=0)
    response = await service.ingest_batch(
        token,
        [
            {"metric": "power", "value": 18.5, "timestamp": event_time.isoformat()},
            {"metric": "door_open", "value": True, "timestamp": event_time.isoformat()},
            {"metric": "mode", "value": "running", "timestamp": event_time.isoformat()},
        ],
    )
    assert response.accepted == 3
    assert response.rejected == 0

    by_id = {row["reading_id"]: row for row in committed_telemetry}
    rids = {s.definition.id: s.reading_id for s in definition.streams()}
    power_rid = rids["r-power"]
    door_rid = rids["r-door"]
    mode_rid = rids["r-mode"]

    assert by_id[power_rid]["value"] == 18.5
    assert by_id[power_rid]["timestamp"] == event_time
    assert by_id[power_rid]["received_at"] > event_time

    assert by_id[door_rid]["value"] is None
    assert by_id[door_rid]["value_bool"] is True
    assert by_id[door_rid]["timestamp"] == event_time

    assert by_id[mode_rid]["value"] is None
    assert by_id[mode_rid]["value_text"] == "running"

    states_by_id = {row["reading_id"]: row for row in committed_state}
    assert states_by_id[mode_rid]["event_time"] == event_time
    assert states_by_id[mode_rid]["received_at"] > event_time
