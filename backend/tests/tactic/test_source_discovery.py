"""Unit tests for bounded MQTT and HTTP source auto-discovery."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from off_key_core.schemas.system import SystemConnection
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.errors import ValidationError
from off_key_domain.services.catalogue.discovery import (
    SourceDiscoveryRequest,
    SourceDiscoveryService,
)


class _FakeMqttClient:
    def __init__(self, messages):
        self._messages = messages
        self.on_connect = None
        self.on_message = None
        self.subscribed = []

    def proxy_set(self, *args, **kwargs):
        pass

    def username_pw_set(self, *args, **kwargs):
        pass

    def tls_set(self, *args, **kwargs):
        pass

    def ws_set_options(self, *args, **kwargs):
        pass

    def connect(self, host, port, keepalive=30):
        pass

    def subscribe(self, topic_filter, qos=0):
        self.subscribed.append(topic_filter)
        for topic, payload in self._messages:
            if self.on_message:
                self.on_message(
                    self, None, SimpleNamespace(topic=topic, payload=payload)
                )

    def loop_start(self):
        if self.on_connect:
            self.on_connect(self, None, None, SimpleNamespace(is_failure=False), None)

    def loop_stop(self):
        pass

    def disconnect(self):
        pass


class _FakeHttpSession:
    def __init__(self, responses):
        self._responses = responses

    def get(self, path, timeout=10.0):
        return self._responses[path]

    def close(self):
        pass


@pytest.mark.asyncio
async def test_mqtt_discovery_infers_devices_streams_and_respects_message_cap():
    p1 = json.dumps({"temp": 41.2, "running": True}).encode()
    p2 = json.dumps({"temp": 41.5, "running": True}).encode()
    messages = [
        ("plant/pump-1/telemetry", p1),
        ("plant/pump-1/telemetry", p2),
        ("$SYS/broker/uptime", b"999"),
        ("plant/pump-2/power", b"12.5"),
        ("plant/pump-3/power", b"99.0"),
    ]
    fake_client = _FakeMqttClient(messages)
    settings = SystemLiveSettings(SYSTEM_LIVE_ALLOWED_HOSTS=["broker.local"])
    session = MagicMock()
    service = SourceDiscoveryService(
        session,
        settings=settings,
        client_factory=lambda *a, **kw: fake_client,
    )

    conn = SystemConnection(id="b1", label="Plant MQTT", host="broker.local", port=1883)
    result = await service.discover(
        SourceDiscoveryRequest(
            connection=conn,
            topic_filter="plant/#",
            duration_seconds=1.0,
            max_messages=3,
        )
    )
    assert result.protocol == "mqtt"
    assert result.messages_inspected == 3
    assert result.truncated is True
    assert fake_client.subscribed == ["plant/#"]
    # $SYS/ was ignored, pump-3 was cut off by max_messages=3
    topics = {s.topic for s in result.streams}
    assert topics == {"plant/pump-1/telemetry", "plant/pump-2/power"}
    ptrs = {(s.topic, s.payload_pointer): s for s in result.streams}
    assert ptrs[("plant/pump-1/telemetry", "/temp")].sample_count == 2
    assert ptrs[("plant/pump-1/telemetry", "/running")].value_type == "boolean"
    assert ptrs[("plant/pump-2/power", None)].value_type == "number"


@pytest.mark.asyncio
async def test_http_discovery_handles_multiple_paths_and_partial_errors():
    responses = {
        "/metrics": (
            200,
            json.dumps({"cpu": 0.42, "status": "ok"}).encode(),
            None,
        ),
        "/missing": (404, b"not found", None),
    }
    settings = SystemLiveSettings(SYSTEM_HTTP_ALLOWED_ORIGINS=["http://api.local:8080"])
    session = MagicMock()
    service = SourceDiscoveryService(
        session,
        settings=settings,
        http_session_factory=lambda *a, **kw: _FakeHttpSession(responses),
    )
    conn = SystemConnection(
        id="h1",
        label="Edge API",
        protocol="http",
        host="api.local",
        port=8080,
        tls=False,
    )
    result = await service.discover(
        SourceDiscoveryRequest(connection=conn, paths=["/metrics", "/missing"])
    )
    assert result.protocol == "http"
    assert result.messages_inspected == 1
    assert len(result.errors) == 1
    assert result.errors[0].path == "/missing"
    assert {(s.topic, s.payload_pointer, s.value_type) for s in result.streams} == {
        ("/metrics", "/cpu", "number"),
        ("/metrics", "/status", "text"),
    }


@pytest.mark.asyncio
async def test_discovery_blocks_unallowlisted_and_push_sources():
    settings = SystemLiveSettings(SYSTEM_ALLOW_UNRESTRICTED_SOURCES=False)
    service = SourceDiscoveryService(MagicMock(), settings=settings)

    with pytest.raises(ValidationError, match="allowlist"):
        await service.discover(
            SourceDiscoveryRequest(
                connection=SystemConnection(
                    id="m1", label="Blocked", host="evil.example.com"
                )
            )
        )

    with pytest.raises(ValidationError, match="MQTT and HTTP"):
        await service.discover(
            SourceDiscoveryRequest(
                connection=SystemConnection(id="p1", label="Push", protocol="push")
            )
        )
