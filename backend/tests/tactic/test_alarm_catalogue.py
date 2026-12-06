"""Alarms name catalogue readings, their device or broker, and their labels."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from off_key_core.db.models import Anomaly
from off_key_core.schemas.alarms import AlarmCreate, AlarmQuery
from off_key_core.schemas.system import SystemDocument, SystemSnapshot
from off_key_tactic_middleware.domain import NotFoundError, ValidationError
from off_key_tactic_middleware.services.data.alarm_catalogue import AlarmCatalogue
from off_key_tactic_middleware.services.data.alarms import AlarmService

CATALOGUE = SystemSnapshot(
    revision=1,
    storage_origin="saved",
    document=SystemDocument(
        connections=[{"id": "broker", "label": "Plant MQTT", "host": "broker"}],
        devices=[{"id": "line", "label": "Line 1", "connection_id": "broker"}],
        streams=[
            {
                "id": "line-temperature",
                "label": "Temperature",
                "connection_id": "broker",
                "device_id": "line",
                "topic": "line/temperature",
            },
            {
                "id": "line-pressure",
                "label": "Pressure",
                "connection_id": "broker",
                "device_id": "line",
                "topic": "line/pressure",
            },
            {
                "id": "hall-temperature",
                "label": "Hall temperature",
                "connection_id": "broker",
                "topic": "hall/temperature",
            },
        ],
    ),
)
NOW = datetime(2026, 11, 6, 12, tzinfo=UTC)


def stored(**fields) -> Anomaly:
    return Anomaly(
        **{
            "alarm_id": "a1",
            "timestamp": NOW,
            "service_id": "",
            "reading_ids": ["line-temperature"],
            "anomaly_type": "spike",
            "anomaly_value": 3.0,
            "value_type": "zscore",
        }
        | fields
    )


def test_a_scope_holds_the_known_readings_and_reports_the_rest():
    scope, unknown = AlarmCatalogue(CATALOGUE).scope(
        ["line-temperature", "hall-temperature", "gone"]
    )
    assert scope == {"line-temperature", "hall-temperature"}
    assert unknown == ["gone"]


def test_a_device_scope_takes_every_reading_and_rejects_an_unknown_device():
    names = AlarmCatalogue(CATALOGUE)
    assert names.device_scope("line") == {"line-temperature", "line-pressure"}
    with pytest.raises(NotFoundError):
        names.device_scope("gone")


def test_alarms_name_the_device_or_broker_and_leave_out_removed_readings():
    names = AlarmCatalogue(CATALOGUE)
    alarm = names.alarm(
        stored(
            reading_ids=["line-pressure", "gone", "line-temperature"],
            service_id="m1",
        ),
    )
    assert alarm.model_dump(exclude={"timestamp"}) == {
        "alarm_id": "a1",
        "device_id": "line",
        "device_label": "Line 1",
        "reading_ids": ["line-pressure", "line-temperature"],
        "reading_labels": {
            "line-pressure": "Pressure",
            "line-temperature": "Temperature",
        },
        "multivariate": True,
        "alarm_type": "spike",
        "value": 3.0,
        "value_type": "zscore",
        "monitor_id": "m1",
    }
    broker = names.alarm(stored(reading_ids=["hall-temperature"]))
    assert (broker.device_id, broker.device_label) == (None, "Plant MQTT")
    assert broker.reading_ids == ["hall-temperature"]
    removed = names.alarm(stored(reading_ids=["removed"]))
    assert (removed.device_id, removed.device_label, removed.reading_ids) == (
        None,
        None,
        [],
    )
    assert removed.monitor_id is None


def test_a_new_alarm_names_readings_of_one_device():
    names = AlarmCatalogue(CATALOGUE)
    assert names.checked(["line-pressure", "line-temperature", "line-pressure"]) == [
        "line-pressure",
        "line-temperature",
    ]
    with pytest.raises(ValidationError):
        names.checked(["line-pressure", "hall-temperature"])
    with pytest.raises(NotFoundError):
        names.checked(["gone"])


async def test_a_new_alarm_over_several_readings_is_multivariate():
    repository = AsyncMock()
    service = AlarmService(AsyncMock(), repository)
    alarm = await service.create_alarm(
        AlarmCreate(
            reading_ids=["line-temperature", "line-pressure"],
            timestamp=NOW,
            alarm_type="ml_tailprob_external",
            value=0.01,
        ),
        CATALOGUE,
    )
    row = repository.add.await_args.args[0]
    assert row.reading_ids == ["line-temperature", "line-pressure"]
    assert (row.service_id, row.value_type) == ("", "tail_pvalue")
    assert alarm.reading_ids == ["line-temperature", "line-pressure"]
    assert alarm.multivariate and alarm.device_id == "line"

    single = await service.create_alarm(
        AlarmCreate(
            reading_ids=["hall-temperature"], timestamp=NOW, alarm_type="x", value=2
        ),
        CATALOGUE,
    )
    row = repository.add.await_args.args[0]
    assert row.reading_ids == ["hall-temperature"]
    assert row.value_type == "zscore"
    assert not single.multivariate


async def test_an_empty_or_unknown_scope_answers_without_reading_alarms():
    repository = AsyncMock()
    service = AlarmService(AsyncMock(), repository)
    for reading_ids, unknown in (([], []), (["gone"], ["gone"])):
        page = await service.query(AlarmQuery(reading_ids=reading_ids), CATALOGUE)
        assert page.items == [] and page.summary.count == 0
        assert page.unknown_reading_ids == unknown
    assert (
        await service.list_alarms(
            CATALOGUE,
            device_id=None,
            stream_ids=["gone"],
            service_id=None,
            limit=10,
        )
        == []
    )
    assert repository.mock_calls == []
    with pytest.raises(ValidationError):
        await service.list_alarms(
            CATALOGUE,
            device_id="line",
            stream_ids=["line-pressure"],
            service_id=None,
            limit=10,
        )
