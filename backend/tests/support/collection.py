"""Collection catalogue builders."""

from off_key_core.schemas.system import SystemDocument
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)


def runtime_catalog(mode="sample", kind="number"):
    """One broker, device and reading, recorded with the given policy."""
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
                    "policy": {"mode": mode, "interval_seconds": 10},
                }
            ],
        }
    )
    return SystemCollectionDefinition(
        document=document, bindings=build_bindings(document), generation="test"
    )
