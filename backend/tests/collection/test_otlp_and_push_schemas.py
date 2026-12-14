"""Unit tests for OTLP/HTTP JSON metrics translation and push source schemas."""

from datetime import UTC, datetime

import pytest
from off_key_core.auth.agents import is_agent_key, new_agent_key
from off_key_core.auth.ingest_tokens import (
    INGEST_TOKEN_PREFIX,
    ingest_token_digest,
    ingest_token_hint,
    is_ingest_token,
    new_ingest_token,
)
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_domain.errors import ValidationError
from off_key_domain.services.collection.otlp import parse_otlp_metrics_json
from off_key_domain.services.collection.push_samples import PushSample
from pydantic import ValidationError as PydanticValidationError


def test_push_connection_schema_and_validation():
    push = SystemConnection(id="push-1", label="Edge Gateway", protocol="push")
    assert push.protocol == "push"
    assert push.host == ""
    assert push.tls is False

    doc = SystemDocument(
        connections=[push],
        streams=[
            SystemStream(
                id="r1",
                label="CPU",
                connection_id="push-1",
                topic="host.cpu.utilization",
            )
        ],
    )
    assert doc.connections[0].protocol == "push"

    with pytest.raises(PydanticValidationError, match="remote host"):
        SystemConnection(
            id="push-bad", label="Bad", protocol="push", host="example.com"
        )
    with pytest.raises(PydanticValidationError, match="credential_ref"):
        SystemConnection(
            id="push-bad2", label="Bad", protocol="push", credential_ref="cred1"
        )
    with pytest.raises(PydanticValidationError, match="hostname or IP"):
        SystemConnection(id="mqtt-empty", label="Bad", protocol="mqtt", host="")


def test_ingest_token_and_agent_key_namespaces_are_disjoint():
    ingest_tok = new_ingest_token()
    agent_key = new_agent_key()

    assert ingest_tok.startswith(INGEST_TOKEN_PREFIX)
    assert is_ingest_token(ingest_tok) is True
    assert is_agent_key(ingest_tok) is False
    assert len(ingest_token_hint(ingest_tok)) == 4
    assert len(ingest_token_digest(ingest_tok)) == 64

    assert is_agent_key(agent_key) is True
    assert is_ingest_token(agent_key) is False


def test_parse_otlp_metrics_json_handles_gauge_sum_and_resource_service():
    payload = {
        "resourceMetrics": [
            {
                "resource": {
                    "attributes": [
                        {
                            "key": "service.name",
                            "value": {"stringValue": "edge-inverter"},
                        }
                    ]
                },
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "power_kw",
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": "1734000000000000000",
                                            "asDouble": 42.5,
                                        }
                                    ]
                                },
                            },
                            {
                                "name": "fault_count",
                                "sum": {
                                    "aggregationTemporality": 1,
                                    "isMonotonic": True,
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": 1734000060000000000,
                                            "asInt": "3",
                                        }
                                    ],
                                },
                            },
                        ]
                    }
                ],
            }
        ]
    }
    samples = parse_otlp_metrics_json(payload, max_samples=100)
    assert len(samples) == 2
    assert samples == [
        PushSample(
            None,
            "edge-inverter/power_kw",
            42.5,
            True,
            datetime.fromtimestamp(1734000000, tz=UTC),
        ),
        PushSample(
            None,
            "edge-inverter/fault_count",
            3.0,
            True,
            datetime.fromtimestamp(1734000060, tz=UTC),
        ),
    ]


def test_parse_otlp_metrics_json_enforces_max_samples_and_shape():
    with pytest.raises(ValidationError):
        parse_otlp_metrics_json({"wrong": []}, max_samples=10)

    payload = {
        "resourceMetrics": [
            {
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "m",
                                "gauge": {
                                    "dataPoints": [
                                        {"asDouble": 1.0},
                                        {"asDouble": 2.0},
                                        {"asDouble": 3.0},
                                    ]
                                },
                            }
                        ]
                    }
                ]
            }
        ]
    }
    with pytest.raises(ValidationError, match="maximum of 2"):
        parse_otlp_metrics_json(payload, max_samples=2)


def _otlp_cpu(resource: dict[str, str], attributes: dict[str, str]) -> dict:
    def attrs(values):
        return [{"key": k, "value": {"stringValue": v}} for k, v in values.items()]

    point = {"asDouble": 1.0, "attributes": attrs(attributes)}
    return {
        "resource": {"attributes": attrs(resource)},
        "scopeMetrics": [
            {"metrics": [{"name": "cpu", "gauge": {"dataPoints": [point]}}]}
        ],
    }


def test_otlp_series_keys_escape_delimiters_so_identities_stay_apart():
    payload = {
        "resourceMetrics": [
            _otlp_cpu({"service.name": "api"}, {"a": "x,b=y"}),
            _otlp_cpu({"service.name": "api"}, {"a": "x", "b": "y"}),
            _otlp_cpu({"service.name": "api/edge"}, {}),
            _otlp_cpu({"service.name": "api", "host.name": "edge"}, {}),
        ]
    }
    topics = [
        sample.topic
        for sample in parse_otlp_metrics_json(payload, max_samples=10)
        if isinstance(sample, PushSample)
    ]
    assert topics == [
        "api/cpu{a=x\\,b\\=y}",
        "api/cpu{a=x,b=y}",
        "api\\/edge/cpu",
        "api/edge/cpu",
    ]
