import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from off_key_core.db.models import Anomaly
from off_key_core.db.table_contracts import readings_key
from off_key_core.schemas.alarms import AlarmCreate
from off_key_core.schemas.system import SystemDocument, SystemSnapshot
from off_key_tactic_middleware.domain import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from off_key_tactic_middleware.services.data.alarms import AlarmService
from sqlalchemy.exc import IntegrityError


def test_an_alarm_carries_its_own_public_id():
    alarm_id = Anomaly.__table__.columns["alarm_id"]
    assert alarm_id.primary_key is True
    assert alarm_id.default is not None


def test_an_alarm_is_unique_by_a_fixed_size_key_of_its_readings():
    wide = [f"{n:0280d}" for n in range(200)]
    assert len(readings_key(wide)) == len(readings_key(["a"])) == 64
    assert readings_key(["a", "b"]) != readings_key(["b", "a"])


CHARGER_READINGS = [
    {
        "id": key,
        "label": key.title(),
        "connection_id": "broker",
        "device_id": "charger",
        "topic": f"charger/{key}",
    }
    for key in ("voltage", "current")
]


def catalogue(*, other_broker: bool = False) -> SystemSnapshot:
    """A charger with two readings, and optionally a reading on another broker."""
    connections = [{"id": "broker", "label": "Site", "host": "broker"}]
    streams = list(CHARGER_READINGS)
    if other_broker:
        connections.append({"id": "other", "label": "Other", "host": "other"})
        streams.append(
            {
                "id": "elsewhere",
                "label": "Elsewhere",
                "connection_id": "other",
                "topic": "other/elsewhere",
            }
        )
    return SystemSnapshot(
        revision=1,
        storage_origin="saved",
        document=SystemDocument(
            connections=connections,
            devices=[{"id": "charger", "label": "Charger", "connection_id": "broker"}],
            streams=streams,
        ),
    )


CATALOGUE = catalogue()


def alarm(**fields) -> AlarmCreate:
    return AlarmCreate(
        **{
            "reading_ids": ["voltage"],
            "timestamp": datetime.now(UTC),
            "alarm_type": "ml_detected",
            "value": 0.91,
        }
        | fields
    )


@pytest.mark.asyncio
async def test_create_alarm_stores_the_named_readings_under_a_new_id():
    session = AsyncMock()
    repository = MagicMock()
    repository.add = AsyncMock()

    service = AlarmService(session, repository)
    result = await service.create_alarm(alarm(), CATALOGUE)

    repository.add.assert_awaited_once()
    call_args = repository.add.await_args.args
    assert len(call_args) == 1
    assert result.alarm_id == call_args[0].alarm_id
    uuid.UUID(result.alarm_id)
    assert (result.device_id, result.reading_ids) == ("charger", ["voltage"])
    assert call_args[0].reading_ids == ["voltage"]
    assert call_args[0].value_type == "zscore"
    assert call_args[0].service_id == ""
    session.commit.assert_awaited_once()


async def persisted(**fields):
    """The anomaly row AlarmService hands to the repository for a payload."""
    repository = MagicMock()
    repository.add = AsyncMock()
    await AlarmService(AsyncMock(), repository).create_alarm(
        alarm(value=0.0012, **fields), CATALOGUE
    )
    return repository.add.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("alarm_type", "value_type", "expected"),
    [
        ("ml_tailprob_univariate", "tail_pvalue", "tail_pvalue"),
        ("ml_tailprob_multivariate", None, "tail_pvalue"),
        ("ml_conformal_static_multivariate", None, "conformal_pvalue"),
    ],
)
async def test_create_alarm_persists_explicit_or_derived_value_type(
    alarm_type, value_type, expected
):
    row = await persisted(alarm_type=alarm_type, value_type=value_type)
    assert row.value_type == expected


@pytest.mark.asyncio
async def test_create_alarm_records_each_named_reading_once():
    row = await persisted(
        reading_ids=["current", "voltage", "current"],
        alarm_type="ml_conformal_static_multivariate",
        value_type="conformal_pvalue",
    )
    assert row.reading_ids == ["current", "voltage"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reading_ids", "error"),
    [
        (["voltage", "gone"], NotFoundError),
        (["voltage", "elsewhere"], ValidationError),
    ],
)
async def test_create_alarm_refuses_unknown_or_unrelated_readings(reading_ids, error):
    with pytest.raises(error):
        await AlarmService(AsyncMock(), MagicMock()).create_alarm(
            alarm(reading_ids=reading_ids), catalogue(other_broker=True)
        )


@pytest.mark.asyncio
async def test_create_alarm_maps_integrity_error_to_conflict():
    session = AsyncMock()
    repository = MagicMock()
    repository.add = AsyncMock(
        side_effect=IntegrityError(
            statement="INSERT INTO anomalies ...",
            params={},
            orig=Exception("duplicate key value violates unique constraint"),
        )
    )

    service = AlarmService(session, repository)

    with pytest.raises(ConflictError, match="Alarm already exists"):
        await service.create_alarm(alarm(), CATALOGUE)

    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_alarm_looks_up_and_deletes_by_id():
    session = AsyncMock()
    repository = MagicMock()
    anomaly = SimpleNamespace(timestamp=datetime.now(UTC), service_id="")
    repository.get = AsyncMock(return_value=anomaly)
    repository.delete = AsyncMock()

    service = AlarmService(session, repository)
    await service.delete_alarm(alarm_id="id-1")

    repository.delete.assert_awaited_once_with(anomaly)
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_alarm_of_unknown_id_is_not_found():
    repository = MagicMock()
    repository.get = AsyncMock(return_value=None)

    with pytest.raises(NotFoundError, match="Alarm not found"):
        await AlarmService(AsyncMock(), repository).delete_alarm(alarm_id="id-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("service_id", ["", "monitor-1"])
async def test_list_alarms_includes_value_type_and_monitor(service_id):
    session = AsyncMock()
    repository = MagicMock()
    timestamp = datetime.now(UTC)
    anomaly = SimpleNamespace(
        alarm_id="anomaly-1",
        timestamp=timestamp,
        reading_ids=["voltage"],
        anomaly_type="ml_tailprob_univariate",
        anomaly_value=0.0025,
        value_type="tail_pvalue",
        service_id=service_id,
    )
    repository.page = AsyncMock(return_value=[anomaly])

    service = AlarmService(session, repository)
    rows = await service.list_alarms(
        CATALOGUE, device_id="charger", stream_ids=None, service_id=None, limit=10
    )

    assert [row.model_dump() for row in rows] == [
        {
            "alarm_id": "anomaly-1",
            "timestamp": timestamp,
            "device_id": "charger",
            "device_label": "Charger",
            "reading_ids": ["voltage"],
            "reading_labels": {"voltage": "Voltage"},
            "multivariate": False,
            "alarm_type": "ml_tailprob_univariate",
            "value": 0.0025,
            "value_type": "tail_pvalue",
            "monitor_id": service_id or None,
        }
    ]
    filters = repository.page.await_args.args[0]
    assert filters.scope == {"voltage", "current"}
