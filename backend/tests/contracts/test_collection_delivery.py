"""Real broker delivery distinguishes fresh observations from retained recovery."""

from off_key_core.schemas.system import SystemDocument
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)
from off_key_core.utils.mqtt_lifecycle import close_client
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.services.collection.collector import SystemCollector
from paho.mqtt.client import Client
from paho.mqtt.enums import CallbackAPIVersion

from tests.support.mqtt import mqtt_broker, wait_until


def _catalog(port: int) -> SystemCollectionDefinition:
    document = SystemDocument.model_validate(
        {
            "connections": [
                {"id": "broker", "label": "Broker", "host": "127.0.0.1", "port": port}
            ],
            "devices": [{"id": "device", "label": "Device", "connection_id": "broker"}],
            "streams": [
                {
                    "id": "temperature",
                    "label": "Temperature",
                    "connection_id": "broker",
                    "device_id": "device",
                    "topic": "device/sensor/0/temperature",
                    "value_type": "number",
                    "policy": {"mode": "original"},
                }
            ],
        }
    )
    return SystemCollectionDefinition(
        document=document, bindings=build_bindings(document), generation="contract"
    )


async def test_broker_preserves_retained_value_and_replays_it_only_as_a_snapshot():
    async with mqtt_broker() as (_, port):
        publisher = Client(CallbackAPIVersion.VERSION2)
        publisher.connect_async("127.0.0.1", port)
        publisher.loop_start()
        settings = SystemLiveSettings(SYSTEM_LIVE_ALLOWED_HOSTS=["127.0.0.1"])
        collector = SystemCollector(settings=settings)
        catalog = _catalog(port)
        topic = catalog.streams()[0].definition.topic
        try:
            await wait_until(publisher.is_connected)
            # Upstream publishes a retained value before the collector connects.
            info = publisher.publish(topic, b"42", qos=1, retain=True)
            await wait_until(info.is_published)

            collector._configure_sources(catalog)
            await wait_until(
                lambda: collector.states.get("broker", {}).get("state") == "connected"
            )
            await wait_until(lambda: collector.buffer.metrics()["sample_slots"] == 1)
            first = collector.buffer.take(now=float("inf"))
            assert len(first) == 1 and first[0].snapshot and first[0].value == 42

            # Fresh live observation goes to original_queue (snapshot=False).
            info = publisher.publish(topic, b"43", qos=1, retain=True)
            await wait_until(info.is_published)
            await wait_until(lambda: collector.buffer.metrics()["original_queue"] == 1)
            fresh = collector.buffer.take()
            assert len(fresh) == 1 and not fresh[0].snapshot and fresh[0].value == 43

            # Reconnecting to the external broker replays 43 only as a snapshot.
            await collector.reconnect("broker")
            await wait_until(
                lambda: collector.states.get("broker", {}).get("state") == "connected"
            )
            await wait_until(lambda: collector.buffer.metrics()["sample_slots"] == 1)
            recovered = collector.buffer.take(now=float("inf"))
            assert (
                len(recovered) == 1
                and recovered[0].snapshot
                and recovered[0].value == 43
            )
            assert collector.buffer.metrics()["original_queue"] == 0
        finally:
            await collector._stop_workers()
            await close_client(publisher)
