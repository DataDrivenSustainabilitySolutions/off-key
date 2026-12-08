"""Real-socket lifecycle contract for TACTIC's external MQTT client."""

import asyncio
import socket
from unittest.mock import MagicMock

import pytest
from amqtt.client import MQTTClient as Publisher
from off_key_core.schemas.system import SystemConnection
from off_key_domain.services.catalogue.system_live_mqtt import LiveMqttWorker

from tests.support.mqtt import (
    mqtt_broker,
    paused_socket_creation,
    wait_until,
    withholding_server,
)

pytestmark = pytest.mark.timeout(15)


def live_worker(port: int, topics: list[str], *, on_message=None, on_state=None):
    return LiveMqttWorker(
        SystemConnection(id="broker", label="Broker", host="127.0.0.1", port=port),
        topics,
        None,
        on_message or MagicMock(),
        on_state or MagicMock(),
    )


async def test_live_stop_during_socket_creation_closes_the_late_socket(monkeypatch):
    paused = paused_socket_creation(monkeypatch)
    async with withholding_server("connack") as peer:
        worker = live_worker(peer.port, ["room/values"])
        worker.start()
        try:
            async with asyncio.timeout(5):
                await paused.created.wait()
            # stop() joins the network thread, which waits on the paused socket.
            stopping = asyncio.create_task(asyncio.to_thread(worker.stop))
            await asyncio.sleep(0.1)
            assert not stopping.done()
            paused.release.set()
            async with asyncio.timeout(5):
                await stopping
            assert worker.client._thread is None
            assert worker.client.socket() is None
            await wait_until(lambda: not peer.writers)
        finally:
            paused.release.set()
            await asyncio.to_thread(worker.stop)


async def test_live_reconnect_after_broker_drop_keeps_one_subscriber():
    topic = "room/live-contract/value"
    received, states = [], []
    async with mqtt_broker() as (broker, port):
        worker = live_worker(
            port,
            [topic],
            on_message=lambda topic, payload, retain: received.append(payload),
            on_state=lambda state, detail: states.append(state),
        )
        publisher = Publisher(client_id="live-contract-publisher")
        worker.start()
        try:
            await wait_until(lambda: states[-1:] == ["connected"])
            await publisher.connect(f"mqtt://127.0.0.1:{port}")
            for index in range(2):
                states.clear()
                worker.client.socket().shutdown(socket.SHUT_RDWR)
                # Paho's own bounded backoff reconnects; _connected resubscribes.
                await wait_until(lambda: states[-1:] == ["connected"])
                assert "reconnecting" in states
                await wait_until(lambda: len(broker._subscriptions.get(topic, [])) == 1)
                await publisher.publish(topic, str(index).encode(), qos=1)
                await wait_until(lambda index=index: len(received) == index + 1)
            assert received == [b"0", b"1"]
        finally:
            await asyncio.to_thread(worker.stop)
            await publisher.disconnect()


async def test_live_refused_credentials_are_not_resent():
    states = []
    async with withholding_server("refuse") as peer:
        worker = live_worker(
            peer.port,
            ["room/values"],
            on_state=lambda state, detail: states.append(state),
        )
        worker.start()
        try:
            await wait_until(lambda: states[-1:] == ["error"])
            # Paho's first reconnect would come after its 1 s minimum delay.
            await asyncio.sleep(2.5)
            assert peer.connections == 1
            assert states == ["error"]
        finally:
            await asyncio.to_thread(worker.stop)
