"""Unit tests for direct CollectionBuffer admission, sampling, and gap telemetry."""

from datetime import UTC, datetime, timedelta

from off_key_core.schemas.system import SystemDocument
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)
from off_key_core.utils.payload_decode import MAX_PAYLOAD_BYTES
from off_key_domain.services.collection.buffer import CollectionBuffer
from off_key_domain.services.collection.models import SourceStampToken


def _catalog(*, mode: str = "sample", kind: str = "number", interval: int = 10):
    document = SystemDocument.model_validate(
        {
            "connections": [
                {"id": "broker", "label": "Broker", "host": "broker.example"}
            ],
            "devices": [{"id": "device", "label": "Device", "connection_id": "broker"}],
            "streams": [
                {
                    "id": "temperature",
                    "label": "Temperature",
                    "connection_id": "broker",
                    "device_id": "device",
                    "topic": "device/sensor/0/temperature",
                    "value_type": kind,
                    "policy": {"mode": mode, "interval_seconds": interval},
                }
            ],
        }
    )
    return SystemCollectionDefinition(
        document=document, bindings=build_bindings(document), generation="gen-1"
    )


def test_sampled_mode_coalesces_latest_and_emits_on_cadence():
    buf = CollectionBuffer()
    catalog = _catalog(mode="sample", interval=10)
    buf.configure(catalog, now=0.0)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    assert buf.receive("temperature", b"21.5", t0)
    assert buf.receive("temperature", b"22.5", t0 + timedelta(seconds=1))
    assert buf.take(now=5.0) == []

    taken = buf.take(now=10.0)
    assert len(taken) == 1
    assert taken[0].value == 22.5
    assert taken[0].received_at == t0 + timedelta(seconds=1)
    item = taken[0].to_write_item()
    assert item.telemetry is not None
    assert item.telemetry.value == 22.5
    assert item.state.value == 22.5
    assert buf.metrics()["coalesced"] == 1


def test_retained_snapshot_updates_state_only_and_never_overwrites_fresher_live():
    buf = CollectionBuffer()
    buf.configure(_catalog(mode="sample", interval=5), now=0.0)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    assert buf.receive("temperature", b"10.0", t0, retained=True)
    assert buf.receive(
        "temperature", b"12.0", t0 + timedelta(seconds=1), retained=False
    )
    # A late retained snapshot cannot displace a live observation.
    assert not buf.receive(
        "temperature", b"9.0", t0 + timedelta(seconds=2), retained=True
    )

    taken = buf.take(now=5.0)
    assert len(taken) == 1
    assert taken[0].value == 12.0
    assert not taken[0].snapshot
    assert buf.metrics()["stale"] == 1

    # Pure snapshot produces state-only CollectionWriteItem (telemetry=None).
    assert buf.receive("temperature", b"15.0", t0 + timedelta(seconds=6), retained=True)
    snap_taken = buf.take(now=10.0)
    assert len(snap_taken) == 1
    snap_item = snap_taken[0].to_write_item()
    assert snap_item.telemetry is None
    assert snap_item.state.is_snapshot is True
    assert snap_item.state.value == 15.0


def test_original_mode_bounds_queue_and_records_explicit_coverage_gaps():
    buf = CollectionBuffer(original_capacity=2)
    buf.configure(_catalog(mode="original"), now=0.0)
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    assert buf.receive("temperature", b"1.0", t0)
    assert buf.receive("temperature", b"2.0", t0 + timedelta(seconds=1))
    gap_time = t0 + timedelta(seconds=2)
    assert not buf.receive("temperature", b"3.0", gap_time)

    metrics = buf.metrics()
    assert metrics["original_queue"] == 2
    assert metrics["overload_dropped"] == 1
    assert metrics["coverage_gaps"] == 1
    assert metrics["last_gap_at"] == gap_time.isoformat()

    taken = buf.take(now=0.0)
    assert [obs.value for obs in taken] == [1.0, 2.0]


def test_invalid_oversized_and_unselected_payloads_rejected():
    buf = CollectionBuffer()
    buf.configure(_catalog(mode="original"), now=0.0)
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    assert not buf.receive("unknown", b"1.0", now)
    assert not buf.receive("temperature", b"not-a-number", now)
    assert not buf.receive("temperature", b"1" * (MAX_PAYLOAD_BYTES + 1), now)

    metrics = buf.metrics()
    assert metrics["unselected"] == 1
    assert metrics["invalid"] == 2


def test_pause_and_configure_return_uncommitted_stamp_tokens():
    buf = CollectionBuffer()
    catalog = _catalog(mode="sample", interval=10)
    buf.configure(catalog, now=0.0)
    token = SourceStampToken(reading_id="temperature", stamp="t1", token_id=7)
    assert buf.receive(
        "temperature", b"42.0", datetime(2026, 1, 1, tzinfo=UTC), stamp_token=token
    )
    dropped = buf.pause()
    assert dropped == [token]
