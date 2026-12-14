"""MQTT sources resume a broker session across restarts and count lost stretches."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from off_key_core.schemas.system import SystemConnection, SystemDocument
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.services.catalogue.system_live_mqtt import LiveMqttWorker
from off_key_domain.services.collection import collector as collector_module
from off_key_domain.services.collection.collector import (
    SystemCollector,
    mqtt_session_id,
)

GOOD = SimpleNamespace(is_failure=False)


def _worker(**options):
    created = {}
    client = MagicMock()
    client.subscribe.return_value = (0, 1)

    def factory(*args, **kwargs):
        created.update(kwargs)
        return client

    gaps = MagicMock()
    worker = LiveMqttWorker(
        SystemConnection(id="broker", label="Broker", host="broker"),
        ["site/temp"],
        None,
        MagicMock(),
        MagicMock(),
        on_gap=gaps,
        client_factory=factory,
        **options,
    )
    return worker, client, created, gaps


def _connect(worker, client, *, session_present):
    worker._connected(
        client, None, SimpleNamespace(session_present=session_present), GOOD, None
    )


def test_a_session_id_keeps_the_broker_session_and_subscribes_with_qos_1():
    worker, client, created, gaps = _worker(session_id="abr0123")
    assert created["client_id"] == "abr0123"
    assert created["clean_session"] is False

    _connect(worker, client, session_present=False)
    client.subscribe.assert_called_with([("site/temp", 1)])
    worker._disconnected(client, None, None, GOOD, None)
    _connect(worker, client, session_present=True)
    gaps.assert_not_called()

    # The broker forgot the session while the worker was away.
    worker._disconnected(client, None, None, GOOD, None)
    _connect(worker, client, session_present=False)
    gaps.assert_called_once_with()


def test_without_a_session_every_reconnect_is_a_gap():
    worker, client, created, gaps = _worker()
    assert created["clean_session"] is True
    assert created["client_id"].startswith("aberration-live-")

    _connect(worker, client, session_present=False)
    gaps.assert_not_called()
    worker._disconnected(client, None, None, GOOD, None)
    _connect(worker, client, session_present=False)
    gaps.assert_called_once_with()


def test_session_ids_are_stable_short_and_differ_between_installations():
    first = mqtt_session_id("7710960827700648775/aberration", "broker")
    assert first == mqtt_session_id("7710960827700648775/aberration", "broker")
    assert first != mqtt_session_id("7710960827700648775/demo", "broker")
    assert first != mqtt_session_id("7710960827700648775/aberration", "other")
    assert len(first) <= 23 and first.isalnum()


def _catalog(*, timestamp_pointer):
    stream = {
        "id": "temp",
        "label": "Temp",
        "connection_id": "broker",
        "device_id": "dev",
        "topic": "site/temp",
        "payload_pointer": "/value",
        "value_type": "number",
        "policy": {"mode": "original"},
    }
    if timestamp_pointer:
        stream["timestamp_pointer"] = "/at"
    document = SystemDocument.model_validate(
        {
            "connections": [
                {"id": "broker", "label": "Broker", "host": "broker.example"}
            ],
            "devices": [{"id": "dev", "label": "Dev", "connection_id": "broker"}],
            "streams": [stream],
        }
    )
    return SystemCollectionDefinition(
        document=document, bindings=build_bindings(document), generation="gen"
    )


def test_collector_keeps_sessions_only_where_readings_state_their_own_time(
    monkeypatch,
):
    """Queued messages replay later, so only a source timestamp places them."""
    workers = []

    def fake_worker(*args, **kwargs):
        worker = MagicMock(**kwargs)
        worker.kwargs = kwargs
        workers.append(worker)
        return worker

    monkeypatch.setattr(collector_module, "LiveMqttWorker", fake_worker)
    collector = SystemCollector(
        settings=SystemLiveSettings(SYSTEM_LIVE_ALLOWED_HOSTS=["broker.example"]),
        session_factory=MagicMock(),
    )
    collector._installation = "7710960827700648775/aberration"

    collector._configure_sources(_catalog(timestamp_pointer=True))
    assert workers[-1].kwargs["session_id"] == mqtt_session_id(
        "7710960827700648775/aberration", "broker"
    )
    collector._configure_sources(_catalog(timestamp_pointer=False))
    assert workers[-1].kwargs["session_id"] is None

    workers[-1].kwargs["on_gap"]()
    metrics = collector.buffer.metrics()
    assert metrics["session_gaps"] == 1
    assert metrics["coverage_gaps"] == 1
    assert metrics["last_gap_at"] is not None
