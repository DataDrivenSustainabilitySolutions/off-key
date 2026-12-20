"""Authenticated database recovery envelopes, verified before deserialization."""

import hashlib
import hmac
import json
import pickle
import platform
from datetime import UTC, datetime
from importlib import metadata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from .config.config import AnomalyDetectionConfig

_DOMAIN = b"OFFKEY-RADAR-RUNTIME-CHECKPOINT-V2\x00"


# Packages whose own classes are pickled into a checkpoint: any change to them,
# even an unreleased commit, can change what the pickle means.
EXACT_PACKAGES = ("nonconform", "aberrant")
# Scientific dependencies whose patch releases keep the layout of what they pickle.
MINOR_PACKAGES = ("numpy", "scipy", "scikit-learn", "pyod")


def _installed(package: str) -> str:
    """A package's version, with its commit when it is installed from git, as
    unreleased commits share one version but not one pickle layout."""
    distribution = metadata.distribution(package)
    origin = distribution.read_text("direct_url.json")
    commit = json.loads(origin).get("vcs_info", {}).get("commit_id") if origin else None
    return f"{distribution.version}+{commit}" if commit else distribution.version


def _minor(version: str) -> str:
    return ".".join(version.split(".")[:2])


def model_runtime() -> dict[str, str]:
    """What a checkpoint's model state depends on.

    A release that keeps all of it restores what monitors learned; one that
    changes any of it makes them calibrate again.
    """
    return {
        "checkpoint_format": "2",
        "python": _minor(platform.python_version()),
        **{package: _minor(metadata.version(package)) for package in MINOR_PACKAGES},
        **{package: _installed(package) for package in EXACT_PACKAGES},
    }


class IncompatibleCheckpoint(ValueError):
    """An authentic checkpoint of this monitor that this launch cannot restore."""


class ProcessorCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    received_message_count: int = Field(default=0, ge=0)
    message_count: int = Field(default=0, ge=0)
    anomaly_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)


class CoverageCheckpoint(BaseModel):
    """Versioned extension point for durable coverage and activity history."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    data: dict[str, Any] = Field(default_factory=dict)


class RuntimeCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detector: dict[str, Any]
    processor: ProcessorCheckpoint = Field(default_factory=ProcessorCheckpoint)
    coverage: CoverageCheckpoint = Field(default_factory=CoverageCheckpoint)
    observation_watermarks: dict[str, dict[str, FiniteFloat]] = Field(
        default_factory=dict
    )
    # The last telemetry log position this state includes; replay continues
    # after it.
    log_position: int = Field(ge=0)
    # Receipt timestamp of log_position, used to bound TimescaleDB chunk scans.
    log_watermark: datetime | None = None


class CheckpointHeader(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(min_length=1)
    format_version: Literal[2] = 2
    configuration_fingerprint: str
    runtime_fingerprint: str
    processed_count: int = Field(ge=0)
    saved_at: datetime

    def signing_bytes(self) -> bytes:
        return json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        ).encode()


class RuntimeCheckpointCodec:
    """Bind opaque model bytes to one monitor, configuration and runtime."""

    def __init__(
        self, service_id: str, config: AnomalyDetectionConfig, secret: bytes
    ) -> None:
        if not secret:
            raise ValueError("Database checkpoints require an authentication secret")
        self.service_id = service_id
        self.secret = secret
        if config.component_graph is not None:
            configuration = {
                "engine": "component_graph",
                "subscription_topics": sorted(config.subscription_topics),
                "sensor_key_strategy": config.sensor_key_strategy,
                "timing": config.timing().model_dump(mode="json"),
                "component_graph_fingerprint": config.component_graph.fingerprint,
            }
            runtime_info = {"checkpoint_format": "2", "engine": "component_graph"}
        else:
            assert config.monitoring is not None and config.pipeline is not None
            configuration = {
                "monitoring": config.monitoring.model_dump(mode="json"),
                "subscription_topics": sorted(config.subscription_topics),
                "sensor_key_strategy": config.sensor_key_strategy,
                "timing": config.timing().model_dump(mode="json"),
                # Presentation metadata is deliberately absent from compatibility.
                "pipeline_fingerprint": config.pipeline.fingerprint,
            }
            runtime_info = model_runtime()
        self.configuration_fingerprint = self._fingerprint(configuration)
        self.runtime_fingerprint = self._fingerprint(runtime_info)

    @staticmethod
    def _fingerprint(value: dict[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def encode(self, snapshot: RuntimeCheckpoint) -> dict[str, Any]:
        header = CheckpointHeader(
            service_id=self.service_id,
            configuration_fingerprint=self.configuration_fingerprint,
            runtime_fingerprint=self.runtime_fingerprint,
            processed_count=snapshot.detector["processed_count"],
            saved_at=datetime.now(UTC),
        )
        # Freeze model objects before releasing the detector's serial owner.
        payload = pickle.dumps(snapshot.model_dump(), protocol=pickle.HIGHEST_PROTOCOL)
        signature = self._sign(header, payload)
        return {**header.model_dump(), "payload": payload, "signature": signature}

    def decode(self, record: dict[str, Any]) -> RuntimeCheckpoint:
        values = dict(record)
        payload = bytes(values.pop("payload"))
        signature = values.pop("signature")
        header = CheckpointHeader.model_validate(values)
        if not hmac.compare_digest(signature, self._sign(header, payload)):
            raise ValueError("Managed checkpoint authentication failed")
        if header.service_id != self.service_id:
            raise ValueError("Managed checkpoint belongs to another monitor")
        if header.configuration_fingerprint != self.configuration_fingerprint:
            raise IncompatibleCheckpoint("the monitor's configuration changed")
        if header.runtime_fingerprint != self.runtime_fingerprint:
            raise IncompatibleCheckpoint("the model runtime changed")
        snapshot = RuntimeCheckpoint.model_validate(pickle.loads(payload))
        if snapshot.detector.get("processed_count") != header.processed_count:
            raise ValueError("Managed checkpoint count does not match its envelope")
        return snapshot

    def _sign(self, header: CheckpointHeader, payload: bytes) -> str:
        return hmac.new(
            self.secret,
            _DOMAIN + header.signing_bytes() + b"\x00" + payload,
            hashlib.sha256,
        ).hexdigest()
