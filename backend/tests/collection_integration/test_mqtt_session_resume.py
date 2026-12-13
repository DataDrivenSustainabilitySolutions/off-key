"""A restarted MQTT source receives what the broker queued while it was away."""

import asyncio
from uuid import uuid4

import pytest
from off_key_core.schemas.system import SystemConnection
from off_key_domain.services.catalogue.system_live_mqtt import LiveMqttWorker
from paho.mqtt.publish import multiple

from . import environment as fixture

pytestmark = fixture.pytestmark
until = fixture.until

BROKER = SystemConnection(id="broker", label="Broker", host="127.0.0.1", port=28884)


async def start(session_id, topic, received, states):
    worker = LiveMqttWorker(
        BROKER,
        [topic],
        None,
        lambda _topic, payload, _retained: received.append(payload.decode()),
        lambda phase, _message: states.append(phase),
        session_id=session_id,
    )
    worker.start()

    async def connected():
        return states and states[-1] == "connected"

    await until(connected)
    return worker


async def publish(topic, values):
    await asyncio.to_thread(
        multiple,
        [{"topic": topic, "payload": str(value), "qos": 1} for value in values],
        hostname="127.0.0.1",
        port=28884,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("persistent", "kept"), [(True, ["2", "3"]), (False, [])])
async def test_restart_receives_messages_queued_while_away(persistent, kept):
    topic = f"session/{uuid4().hex}"
    session_id = f"abr{uuid4().hex[:20]}" if persistent else None
    received: list[str] = []
    states: list[str] = []

    worker = await start(session_id, topic, received, states)
    await publish(topic, [1])

    async def first_arrived():
        return received == ["1"]

    await until(first_arrived)
    await asyncio.to_thread(worker.stop)

    await publish(topic, [2, 3])
    worker = await start(session_id, topic, received, states)
    await publish(topic, [4])

    async def caught_up():
        return received[-1:] == ["4"]

    try:
        await until(caught_up)
    finally:
        await asyncio.to_thread(worker.stop)
    assert received == ["1", *kept, "4"]
