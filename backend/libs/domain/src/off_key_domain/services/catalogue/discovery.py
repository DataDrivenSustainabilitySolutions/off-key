"""Bounded live source auto-discovery for MQTT brokers and HTTP JSON endpoints."""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import suppress
from threading import Event, Lock
from typing import Literal, Self
from uuid import uuid4

from off_key_core.db.system import SystemConfiguration
from off_key_core.schemas.system import SystemConnection, SystemDocument
from off_key_core.utils.mqtt_lifecycle import close_client_blocking
from off_key_core.utils.payload_decode import MAX_PAYLOAD_BYTES
from off_key_core.utils.payload_discovery import (
    DiscoveredValueType,
    discover_payload_fields,
)
from paho.mqtt.client import Client
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from ...config.system_live import SystemLiveSettings, get_system_live_settings
from ...errors import NotFoundError, ValidationError
from .address_guard import BlockedAddress
from .broker_access import (
    BrokerRouteAccess,
    DbCredentials,
    ResolvedBroker,
    ResolvedHttpSource,
    resolve_broker,
)
from .source_credentials import load_db_credentials
from .system_live_http import HttpSession
from .system_live_mqtt import configure_client, refusal_message

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(value: str, fallback: str) -> str:
    cleaned = _SLUG_RE.sub("-", value.lower()).strip("-")
    return (cleaned or fallback)[:48]


def _human_label(raw: str) -> str:
    cleaned = raw.strip("/").replace("_", " ").replace("-", " ")
    return (cleaned or "Reading")[:80]


def _mqtt_device_prefix(topic: str) -> tuple[str, str]:
    """Derive a candidate device grouping and leaf label from an MQTT topic."""
    parts = [p for p in topic.split("/") if p]
    if len(parts) >= 2:
        device_key = "/".join(parts[:-1])
        leaf = parts[-1]
        return device_key, leaf
    return "default", (parts[0] if parts else topic)


class SourceDiscoveryRequest(BaseModel):
    """Parameters for bounded auto-discovery against a saved or draft source."""

    model_config = ConfigDict(extra="forbid")

    connection_id: str | None = Field(default=None, min_length=1, max_length=160)
    connection: SystemConnection | None = None
    # MQTT options
    topic_filter: str = Field(default="#", min_length=1, max_length=256)
    duration_seconds: float = Field(default=5.0, ge=0.5, le=15.0)
    max_messages: int = Field(default=200, ge=1, le=500)
    max_topics: int = Field(default=50, ge=1, le=100)
    # HTTP options
    paths: list[str] = Field(default_factory=list, max_length=10)
    timeout_seconds: float = Field(default=10.0, ge=1.0, le=15.0)
    # Shared output cap
    max_streams: int = Field(default=200, ge=1, le=500)

    @model_validator(mode="after")
    def require_one_source(self) -> Self:
        if bool(self.connection_id) == bool(self.connection):
            raise ValueError("Provide either connection_id or connection, not both")
        if any(ord(c) < 32 or ord(c) == 127 for c in self.topic_filter):
            raise ValueError("topic_filter must not contain control characters")
        for path in self.paths:
            if not path.startswith("/") or any(
                ord(c) <= 32 or ord(c) == 127 for c in path
            ):
                raise ValueError(
                    "Each HTTP discovery path must start with / and contain no spaces"
                )
        return self


class DiscoveredDevice(BaseModel):
    id: str
    label: str
    kind: str = "device"


class DiscoveredStream(BaseModel):
    topic: str
    payload_pointer: str | None = None
    value_type: DiscoveredValueType
    label: str
    device_id: str
    sample_value: float | bool | str
    sample_count: int = 1


class DiscoveryPathError(BaseModel):
    path: str
    error: str


class SourceDiscoveryResult(BaseModel):
    protocol: Literal["mqtt", "http"]
    connection_id: str
    devices: list[DiscoveredDevice] = Field(default_factory=list)
    streams: list[DiscoveredStream] = Field(default_factory=list)
    messages_inspected: int = 0
    truncated: bool = False
    errors: list[DiscoveryPathError] = Field(default_factory=list)
    duration_ms: int = 0


class _MqttDiscoveryCollector:
    """Bounded in-memory accumulator for one MQTT auto-discovery pass."""

    def __init__(
        self,
        *,
        max_messages: int,
        max_topics: int,
        max_streams: int,
        done: Event,
    ) -> None:
        self.max_messages = max_messages
        self.max_topics = max_topics
        self.max_streams = max_streams
        self.done = done
        self.guard = Lock()
        self.messages_seen = 0
        self.truncated = False
        self.seen_topics: set[str] = set()
        self.discovered: dict[
            tuple[str, str | None],
            tuple[DiscoveredValueType, float | bool | str, int],
        ] = {}

    def record(self, topic: str, payload: bytes) -> None:
        if not topic or topic.startswith("$SYS/"):
            return
        with self.guard:
            if self.messages_seen >= self.max_messages:
                self.truncated = True
                self.done.set()
                return
            self.messages_seen += 1
            if not self._admit_topic(topic):
                return
            self._record_fields(topic, payload)
            if self.messages_seen >= self.max_messages:
                self.truncated = True
                self.done.set()

    def _admit_topic(self, topic: str) -> bool:
        if topic in self.seen_topics:
            return True
        if len(self.seen_topics) >= self.max_topics:
            self.truncated = True
            return False
        self.seen_topics.add(topic)
        return True

    def _record_fields(self, topic: str, payload: bytes) -> None:
        if len(payload) > MAX_PAYLOAD_BYTES:
            self.truncated = True
            return
        fields, field_truncated = discover_payload_fields(payload)
        if field_truncated:
            self.truncated = True
        for field in fields:
            key = (topic, field.payload_pointer)
            if key in self.discovered:
                vtype, sample, count = self.discovered[key]
                self.discovered[key] = (vtype, sample, count + 1)
            elif len(self.discovered) < self.max_streams:
                self.discovered[key] = (field.value_type, field.sample_value, 1)
            else:
                self.truncated = True


def _build_mqtt_inventory(
    connection: SystemConnection,
    discovered: dict[
        tuple[str, str | None],
        tuple[DiscoveredValueType, float | bool | str, int],
    ],
) -> tuple[list[DiscoveredDevice], list[DiscoveredStream]]:
    devices_map: dict[str, DiscoveredDevice] = {}
    streams: list[DiscoveredStream] = []
    for (topic, pointer), (vtype, sample, count) in sorted(
        discovered.items(), key=lambda item: (item[0][0], item[0][1] or "")
    ):
        device_key, leaf = _mqtt_device_prefix(topic)
        dev_id = f"dev-{_slug(device_key, 'device')}"
        if dev_id not in devices_map:
            label_src = device_key if device_key != "default" else connection.label
            devices_map[dev_id] = DiscoveredDevice(
                id=dev_id, label=_human_label(label_src)
            )
        field_name = pointer.rsplit("/", 1)[-1] if pointer else leaf
        streams.append(
            DiscoveredStream(
                topic=topic,
                payload_pointer=pointer,
                value_type=vtype,
                label=_human_label(field_name),
                device_id=dev_id,
                sample_value=sample,
                sample_count=count,
            )
        )
    return list(devices_map.values()), streams


def discover_mqtt_blocking(
    resolved: ResolvedBroker,
    *,
    topic_filter: str,
    duration_seconds: float,
    max_messages: int,
    max_topics: int,
    max_streams: int,
    client_factory=Client,
    clock=time.monotonic,
) -> SourceDiscoveryResult:
    """Subscribe to ``topic_filter`` up to ``duration_seconds`` or ``max_messages``."""
    started = clock()
    connection = resolved.connection
    done = Event()
    connect_error: list[str] = []
    collector = _MqttDiscoveryCollector(
        max_messages=max_messages,
        max_topics=max_topics,
        max_streams=max_streams,
        done=done,
    )

    client = client_factory(
        CallbackAPIVersion.VERSION2,
        client_id=f"aberration-discover-{uuid4().hex[:12]}",
        clean_session=True,
        transport="websockets" if connection.transport == "websocket" else "tcp",
        reconnect_on_failure=False,
    )
    configure_client(
        client,
        connection,
        resolved.credential,
        resolved.proxy,
        guarded=resolved.guarded,
    )

    def on_connect(cli, _userdata, _flags, reason_code, _properties=None):
        if getattr(reason_code, "is_failure", False):
            connect_error.append(refusal_message(reason_code))
            done.set()
            return
        cli.subscribe(topic_filter, qos=0)

    def on_message(_cli, _userdata, message):
        collector.record(
            getattr(message, "topic", ""),
            bytes(getattr(message, "payload", b"") or b""),
        )

    client.on_connect = on_connect
    client.on_message = on_message

    try:
        client.connect(connection.host, connection.port, keepalive=30)
        client.loop_start()
        done.wait(timeout=duration_seconds)
    except BlockedAddress as error:
        connect_error.append(str(error))
    except OSError:
        connect_error.append("Could not connect to the MQTT broker for discovery.")
    finally:
        with suppress(Exception):
            close_client_blocking(client)

    devices, streams = _build_mqtt_inventory(connection, collector.discovered)
    errors = [DiscoveryPathError(path=topic_filter, error=msg) for msg in connect_error]
    return SourceDiscoveryResult(
        protocol="mqtt",
        connection_id=connection.id,
        devices=devices,
        streams=streams,
        messages_inspected=collector.messages_seen,
        truncated=collector.truncated,
        errors=errors,
        duration_ms=int((clock() - started) * 1000),
    )


def discover_http_blocking(
    resolved: ResolvedHttpSource,
    *,
    paths: list[str],
    timeout_seconds: float,
    max_streams: int,
    session_factory=HttpSession,
    clock=time.monotonic,
) -> SourceDiscoveryResult:
    """Issue bounded GET requests for each path and infer JSON Pointer fields."""
    started = clock()
    connection = resolved.connection
    http = session_factory(
        connection,
        resolved.credential,
        resolved.proxy,
        timeout=min(timeout_seconds, 5.0),
        **({"guarded": True} if resolved.guarded else {}),
    )
    devices_map: dict[str, DiscoveredDevice] = {}
    streams: list[DiscoveredStream] = []
    errors: list[DiscoveryPathError] = []
    messages_seen = 0
    truncated = False

    try:
        for path in paths:
            try:
                status, body, _ = http.get(path, timeout=timeout_seconds)
            except TimeoutError:
                errors.append(DiscoveryPathError(path=path, error="Request timed out."))
                continue
            except BlockedAddress as error:
                errors.append(DiscoveryPathError(path=path, error=str(error)))
                break
            except Exception:
                errors.append(
                    DiscoveryPathError(
                        path=path, error="Could not reach HTTP endpoint."
                    )
                )
                continue

            if status < 200 or status >= 300:
                errors.append(
                    DiscoveryPathError(path=path, error=f"HTTP status {status}.")
                )
                continue

            messages_seen += 1
            fields, field_truncated = discover_payload_fields(body)
            if field_truncated:
                truncated = True
            dev_slug = _slug(path.split("?", 1)[0], "endpoint")
            dev_id = f"dev-{dev_slug}"
            if fields and dev_id not in devices_map:
                devices_map[dev_id] = DiscoveredDevice(
                    id=dev_id,
                    label=_human_label(path.split("?", 1)[0] or connection.label),
                )
            for field in fields:
                if len(streams) >= max_streams:
                    truncated = True
                    break
                field_name = (
                    field.payload_pointer.rsplit("/", 1)[-1]
                    if field.payload_pointer
                    else dev_slug
                )
                streams.append(
                    DiscoveredStream(
                        topic=path,
                        payload_pointer=field.payload_pointer,
                        value_type=field.value_type,
                        label=_human_label(field_name),
                        device_id=dev_id,
                        sample_value=field.sample_value,
                        sample_count=1,
                    )
                )
    finally:
        with suppress(Exception):
            http.close()

    return SourceDiscoveryResult(
        protocol="http",
        connection_id=connection.id,
        devices=list(devices_map.values()),
        streams=streams,
        messages_inspected=messages_seen,
        truncated=truncated,
        errors=errors,
        duration_ms=int((clock() - started) * 1000),
    )


class SourceDiscoveryService:
    """Bounded live discovery for MQTT and HTTP sources under operator access rules."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: SystemLiveSettings | None = None,
        client_factory=Client,
        http_session_factory=HttpSession,
        slots: asyncio.Semaphore | None = None,
    ) -> None:
        self.session = session
        self.settings = settings or get_system_live_settings()
        self.client_factory = client_factory
        self.http_session_factory = http_session_factory
        self.slots = slots or asyncio.Semaphore(
            self.settings.SYSTEM_CONNECTION_CHECK_CONCURRENCY
        )

    async def _resolve_connection(
        self, request: SourceDiscoveryRequest
    ) -> SystemConnection:
        if request.connection is not None:
            return request.connection
        config_row = await self.session.get(SystemConfiguration, 1)
        if config_row is None:
            raise NotFoundError(f"Source '{request.connection_id}' not found.")
        document = SystemDocument.model_validate(config_row.document)
        connection = next(
            (c for c in document.connections if c.id == request.connection_id), None
        )
        if connection is None:
            raise NotFoundError(f"Source '{request.connection_id}' not found.")
        return connection

    async def discover(self, request: SourceDiscoveryRequest) -> SourceDiscoveryResult:
        connection = await self._resolve_connection(request)
        if connection.protocol == "push":
            raise ValidationError(
                "Auto-discovery applies to MQTT and HTTP sources; push sources "
                "receive metrics directly via POST /v1/ingest."
            )
        if connection.protocol == "http" and not request.paths:
            raise ValidationError(
                "Provide at least one HTTP path (e.g. ['/metrics']) to discover."
            )

        refs = (
            {(connection.protocol, connection.credential_ref)}
            if connection.credential_ref
            else set()
        )
        db_credentials: DbCredentials = await load_db_credentials(
            self.session, refs=refs, settings=self.settings
        )
        access = BrokerRouteAccess(self.settings)(connection)
        resolved = resolve_broker(
            self.settings, connection, access, db_credentials=db_credentials
        )
        if resolved == "host_not_allowed":
            raise ValidationError(
                "The HTTP source is outside the operator's HTTP origin allowlist."
                if connection.protocol == "http"
                else "The MQTT broker is outside the operator's broker allowlist."
            )
        if resolved == "credential_missing":
            raise ValidationError(
                "The source's credential reference is not configured."
            )

        async with self.slots:
            if isinstance(resolved, ResolvedHttpSource):
                return await asyncio.to_thread(
                    discover_http_blocking,
                    resolved,
                    paths=request.paths,
                    timeout_seconds=request.timeout_seconds,
                    max_streams=request.max_streams,
                    session_factory=self.http_session_factory,
                )
            return await asyncio.to_thread(
                discover_mqtt_blocking,
                resolved,
                topic_filter=request.topic_filter,
                duration_seconds=request.duration_seconds,
                max_messages=request.max_messages,
                max_topics=request.max_topics,
                max_streams=request.max_streams,
                client_factory=self.client_factory,
            )
