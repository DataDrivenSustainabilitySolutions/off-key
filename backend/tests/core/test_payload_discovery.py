"""Unit tests for bounded RFC 6901 payload field discovery."""

import json

from off_key_core.schemas.system import SystemStream
from off_key_core.utils.payload_decode import MAX_PAYLOAD_BYTES, PayloadDecoder
from off_key_core.utils.payload_discovery import discover_payload_fields


def test_discover_nested_json_round_trips_through_payload_decoder():
    raw = json.dumps(
        {
            "metrics": {
                "temp/celsius": 24.5,
                "a~b": "18.25",
                "online": True,
                "mode": "cooling",
                "null_ignored": None,
            },
            "phases": [230.1, 231.4],
        }
    ).encode("utf-8")

    fields, truncated = discover_payload_fields(raw)
    assert truncated is False
    by_ptr = {f.payload_pointer: f for f in fields}
    assert set(by_ptr) == {
        "/metrics/temp~1celsius",
        "/metrics/a~0b",
        "/metrics/online",
        "/metrics/mode",
        "/phases/0",
        "/phases/1",
    }
    assert by_ptr["/metrics/temp~1celsius"].value_type == "number"
    assert by_ptr["/metrics/a~0b"].value_type == "number"
    assert by_ptr["/metrics/a~0b"].sample_value == 18.25
    assert by_ptr["/metrics/online"].value_type == "boolean"
    assert by_ptr["/metrics/mode"].value_type == "text"

    # Every discovered field must decode identically via PayloadDecoder.
    decoder = PayloadDecoder(raw)
    for field in fields:
        stream = SystemStream(
            id="s1",
            label="Test",
            connection_id="c1",
            topic="t",
            payload_pointer=field.payload_pointer,
            value_type=field.value_type,
        )
        assert decoder.value(stream) == field.sample_value


def test_discover_bare_scalars_and_caps():
    fields, truncated = discover_payload_fields(b"42.75")
    assert not truncated
    assert len(fields) == 1
    assert fields[0].payload_pointer is None
    assert fields[0].value_type == "number"
    assert fields[0].sample_value == 42.75

    # Field cap sets truncated=True
    big = json.dumps({f"k{i}": i for i in range(25)}).encode("utf-8")
    capped, was_truncated = discover_payload_fields(big, max_fields=10)
    assert len(capped) == 10
    assert was_truncated is True

    # Oversized payload rejected safely
    oversized, over_trunc = discover_payload_fields(b"x" * (MAX_PAYLOAD_BYTES + 1))
    assert oversized == []
    assert over_trunc is True
