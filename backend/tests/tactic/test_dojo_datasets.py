"""Dojo datasets: CSV parsing, frozen copies of history, and admin-only routes."""

import asyncio
import csv
import io
import math
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from off_key_core.auth.agents import agent_key_digest, new_agent_key
from off_key_core.db.models import (
    Agent,
    DojoDataset,
    DojoPoint,
    SystemCollectionConfiguration,
    Telemetry,
    User,
)
from off_key_core.schemas.dojo import (
    CsvImportQuery,
    DatasetChange,
    DatasetFromHistory,
    DatasetListQuery,
    DatasetPointsQuery,
)
from off_key_core.schemas.members import MemberInvitation
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    build_bindings,
)
from off_key_domain.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from off_key_domain.services.accounts.members import MemberService
from off_key_domain.services.dojo import datasets as dataset_module
from off_key_domain.services.dojo.csv_import import (
    detect_delimiter,
    parse_timestamp,
    read_points,
)
from off_key_domain.services.dojo.datasets import DojoDatasets
from off_key_radar.dojo.local import replay_csv
from off_key_radar.dojo.worker import DojoWorker, WorkerOptions
from pydantic import ValidationError as SchemaError
from sqlalchemy import MetaData, func, select, text

from tests.support.dojo import create_dojo_tables
from tests.support.env import set_auth_env
from tests.support.gateway import gateway_app
from tests.support.http import asgi_client
from tests.support.membership import PASSWORD, bootstrap
from tests.support.pipelines import chained, quick
from tests.support.system_document import document
from tests.support.tokens import access_token

T0 = datetime(2026, 3, 1, tzinfo=UTC)


def points(body: str, **query):
    declared, rows = read_points(body.encode(), CsvImportQuery(name="test", **query))
    return declared, list(rows)


def test_history_series_names_preserve_labels_that_already_contain_suffixes():
    labels = ["Temperature", "Temperature", "Temperature (2)", "Temperature"]
    assert dataset_module._unique_names(labels) == [
        "Temperature",
        "Temperature (3)",
        "Temperature (2)",
        "Temperature (4)",
    ]


# ---------------------------------------------------------------------------
# CSV parsing
# ---------------------------------------------------------------------------


def test_wide_csv_reads_one_series_per_column_and_skips_empty_cells():
    declared, rows = points(
        "time,temperature,humidity\n"
        "2026-03-01T00:00:00Z,20.5,40\n"
        "2026-03-01T00:01:00Z,,41\n"
    )
    assert declared == ["temperature", "humidity"]
    assert rows == [
        ("temperature", T0, 20.5),
        ("humidity", T0, 40.0),
        ("humidity", T0 + timedelta(minutes=1), 41.0),
    ]


def test_long_csv_names_series_where_they_appear():
    declared, rows = points(
        "Series,Timestamp,Value\nflow,2026-03-01 00:00:00,1.5\npressure,1772323200,2\n",
        layout="long",
    )
    assert declared == []
    assert rows == [("flow", T0, 1.5), ("pressure", T0, 2.0)]


def test_semicolon_csv_accepts_a_decimal_comma():
    declared, rows = points("zeit;wert\n2026-03-01T01:00:00+01:00;1,25\n")
    assert declared == ["wert"]
    assert rows == [("wert", T0, 1.25)]


def test_named_timestamp_column_may_sit_anywhere():
    declared, rows = points("a,at,b\n1,2026-03-01T00:00:00Z,2\n", timestamp_column="AT")
    assert declared == ["a", "b"]
    assert rows == [("a", T0, 1.0), ("b", T0, 2.0)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-03-01T00:00:00", T0),
        ("2026-03-01T00:00:00Z", T0),
        ("1772323200", T0),
        ("1772323200000", T0),
        ("1772323200.5", T0 + timedelta(milliseconds=500)),
    ],
)
def test_timestamps_are_iso_or_epoch_and_default_to_utc(text, expected):
    assert parse_timestamp(text) == expected


def test_delimiter_follows_the_header():
    assert detect_delimiter("a;b;c") == ";"
    assert detect_delimiter("a\tb") == "\t"
    assert detect_delimiter("single") == ","


@pytest.mark.parametrize(
    ("body", "query", "message"),
    [
        ("", {}, "empty"),
        ("time\n2026-03-01,1\n", {}, "at least one value column"),
        ("time,a,a\n", {}, "unique"),
        ("time,a\nyesterday,1\n", {}, "Line 2"),
        ("time,a\n2026-03-01,warm\n", {}, "'warm' in 'a'"),
        ("time,a\n2026-03-01,nan\n", {}, "finite"),
        ("series,timestamp\n", {"layout": "long"}, "column named 'value'"),
    ],
)
def test_unreadable_csv_names_the_problem(body, query, message):
    with pytest.raises(ValidationError, match=message):
        points(body, **query)


def test_non_utf8_csv_is_rejected():
    with pytest.raises(ValidationError, match="UTF-8"):
        _, rows = read_points(b"time,a\n2026-03-01,\xff\n", CsvImportQuery(name="x"))
        list(rows)


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def dojo_database(member_database, monkeypatch):
    set_auth_env(monkeypatch)
    engine, sessions = member_database
    async with engine.begin() as connection:
        # A copy of the telemetry table skips its hypertable hook, whose
        # function lives outside this test's schema.
        await connection.run_sync(Telemetry.__table__.to_metadata(MetaData()).create)
        await connection.run_sync(create_dojo_tables)
        await connection.run_sync(SystemCollectionConfiguration.__table__.create)
    return sessions


async def admin_id(sessions):
    return await bootstrap(sessions)


@pytest.mark.asyncio
async def test_csv_import_stores_series_and_pages_points(dojo_database, monkeypatch):
    monkeypatch.setattr(dataset_module, "COPY_BATCH", 2)
    creator = await admin_id(dojo_database)
    rows = "\n".join(
        f"{(T0 + timedelta(minutes=i)).isoformat()},{i},{'' if i % 2 else i * 10}"
        for i in range(5)
    )
    async with dojo_database() as session:
        view = await DojoDatasets(session).import_csv(
            f"time,a,b,never\n{rows}\n".encode(),
            CsvImportQuery(name="  Pump trip  ", filename="pump.csv"),
            created_by=creator,
        )
    assert view.name == "Pump trip"
    assert view.origin == "csv"
    assert view.point_count == 8
    assert (view.start_at, view.end_at) == (T0, T0 + timedelta(minutes=4))
    assert [(item.name, item.position, item.point_count) for item in view.series] == [
        ("a", 0, 5),
        ("b", 1, 3),
    ]
    assert view.source["filename"] == "pump.csv"
    async with dojo_database() as session:
        service = DojoDatasets(session)
        first = await service.points(
            view.id, view.series[0].id, DatasetPointsQuery(limit=3)
        )
        rest = await service.points(
            view.id,
            view.series[0].id,
            DatasetPointsQuery(after=first.next_after, limit=3),
        )
        listed = await service.list(DatasetListQuery())
    assert [item.value for item in first.items] == [0, 1, 2]
    assert [item.value for item in rest.items] == [3, 4]
    assert rest.next_after is None
    assert [(item.id, item.series_count) for item in listed.items] == [(view.id, 2)]


@pytest.mark.asyncio
async def test_a_series_profile_reads_its_first_values(dojo_database, monkeypatch):
    monkeypatch.setattr(dataset_module, "PROFILE_POINTS", 200)
    rows = "\n".join(
        f"{(T0 + timedelta(hours=i)).isoformat()},{math.sin(2 * math.pi * i / 24)}"
        for i in range(240)
    )
    async with dojo_database() as session:
        view = await DojoDatasets(session).import_csv(
            f"time,load\n{rows}\n".encode(),
            CsvImportQuery(name="Load"),
            created_by=None,
        )
    async with dojo_database() as session:
        service = DojoDatasets(session)
        profile = await service.profile(view.id, view.series[0].id)
        with pytest.raises(NotFoundError):
            await service.profile("elsewhere", view.series[0].id)
    assert (profile.name, profile.count, profile.interval_seconds) == (
        "load",
        240,
        3600,
    )
    assert profile.autocorrelation[0].seasons[0].observations == 24
    assert profile.notes == ["The profile reads the first 200 of 240 values."]


@pytest.mark.asyncio
async def test_a_dataset_profile_shares_its_reads_among_the_series(
    dojo_database, monkeypatch
):
    monkeypatch.setattr(dataset_module, "DATASET_PROFILE_POINTS", 400)
    rows = "\n".join(
        f"{(T0 + timedelta(hours=i)).isoformat()},{math.sin(i / 4)},"
        f"{2 * math.sin(i / 4)},{int(100 <= i < 110)}"
        for i in range(240)
    )
    async with dojo_database() as session:
        view = await DojoDatasets(session).import_csv(
            f"time,load,twice,fault\n{rows}\n".encode(),
            CsvImportQuery(name="Load", label_column="fault"),
            created_by=None,
        )
    async with dojo_database() as session:
        service = DojoDatasets(session)
        profile = await service.profile_dataset(view.id)
        one = await service.profile(view.id, view.series[0].id)
        with pytest.raises(NotFoundError):
            await service.profile_dataset("elsewhere")
    assert [item.name for item in profile.series] == ["load", "twice"]
    assert [item.count for item in profile.series] == [240, 240]
    assert profile.series[0].notes == ["The profile reads the first 200 of 240 values."]
    [pair] = profile.pairs
    assert (pair.first, pair.second, pair.level) == ("load", "twice", 1)
    assert profile.labels is not None and profile.labels.count == 1
    assert one.labelled_shift is not None and one.values is not None


@pytest.mark.asyncio
async def test_rejected_csv_leaves_nothing_behind(dojo_database, monkeypatch):
    monkeypatch.setattr(dataset_module, "COPY_BATCH", 1)
    async with dojo_database() as session:
        with pytest.raises(ValidationError, match="same timestamp"):
            await DojoDatasets(session).import_csv(
                b"time,a\n2026-03-01T00:00:00Z,1\n2026-03-01T00:00:00Z,2\n",
                CsvImportQuery(name="duplicate"),
                created_by=None,
            )
        await session.rollback()
    monkeypatch.setattr(dataset_module, "MAX_DATASET_POINTS", 2)
    async with dojo_database() as session:
        with pytest.raises(ValidationError, match="at most 2 points"):
            await DojoDatasets(session).import_csv(
                b"time,a\n1,1\n2,2\n3,3\n", CsvImportQuery(name="big"), created_by=None
            )
        await session.rollback()
    async with dojo_database() as session:
        assert await session.scalar(select(func.count()).select_from(DojoDataset)) == 0
        assert await session.scalar(select(func.count()).select_from(DojoPoint)) == 0


async def seed_history(sessions):
    catalogue = document()
    bindings = build_bindings(catalogue)
    definition = SystemCollectionDefinition(document=catalogue, bindings=bindings)
    async with sessions() as session:
        session.add(
            SystemCollectionConfiguration(
                id=1,
                revision=1,
                document=definition.model_dump(mode="json"),
                updated_by="test",
            )
        )
        session.add_all(
            Telemetry(
                reading_id="temperature-1",
                timestamp=T0 + timedelta(minutes=i),
                value=float(i),
            )
            for i in range(10)
        )
        await session.commit()


@pytest.mark.asyncio
async def test_history_copy_is_frozen_and_keeps_its_reading(dojo_database):
    await seed_history(dojo_database)
    request = DatasetFromHistory(
        name="Office",
        reading_ids=["temperature-1"],
        start=T0 + timedelta(minutes=2),
        end=T0 + timedelta(minutes=6),
    )
    async with dojo_database() as session:
        view = await DojoDatasets(session).import_history(request, created_by=None)
    assert view.origin == "history"
    assert view.point_count == 4
    [series] = view.series
    assert (series.name, series.unit, series.reading_id) == (
        "Temperature",
        "°C",
        "temperature-1",
    )
    assert (series.start_at, series.end_at) == (
        T0 + timedelta(minutes=2),
        T0 + timedelta(minutes=5),
    )
    async with dojo_database() as session:
        await session.execute(Telemetry.__table__.delete())
        await session.commit()
        page = await DojoDatasets(session).points(
            view.id, series.id, DatasetPointsQuery()
        )
    assert [item.value for item in page.items] == [2, 3, 4, 5]


@pytest.mark.asyncio
async def test_history_copy_without_a_start_takes_everything_stored(dojo_database):
    await seed_history(dojo_database)
    request = DatasetFromHistory(
        name="All of it", reading_ids=["temperature-1"], end=T0 + timedelta(days=1)
    )
    async with dojo_database() as session:
        view = await DojoDatasets(session).import_history(request, created_by=None)
    assert view.point_count == 10
    assert (view.start_at, view.end_at) == (T0, T0 + timedelta(minutes=9))
    assert view.source["start"] is None
    # The end still bounds the copy.
    async with dojo_database() as session:
        early = await DojoDatasets(session).import_history(
            DatasetFromHistory(
                name="Early",
                reading_ids=["temperature-1"],
                end=T0 + timedelta(minutes=3),
            ),
            created_by=None,
        )
    assert early.point_count == 3


def test_history_window_needs_an_aware_end_after_its_start():
    with pytest.raises(SchemaError, match="time zone"):
        DatasetFromHistory(name="x", reading_ids=["a"], end=datetime(2026, 3, 1))
    with pytest.raises(SchemaError, match="end must be after start"):
        DatasetFromHistory(name="x", reading_ids=["a"], start=T0, end=T0)


@pytest.mark.asyncio
async def test_history_copy_rejects_unknown_readings_and_empty_windows(dojo_database):
    await seed_history(dojo_database)
    async with dojo_database() as session:
        service = DojoDatasets(session)
        with pytest.raises(ValidationError, match="missing-1"):
            await service.import_history(
                DatasetFromHistory(
                    name="x",
                    reading_ids=["missing-1"],
                    start=T0,
                    end=T0 + timedelta(hours=1),
                ),
                created_by=None,
            )

        with pytest.raises(ValidationError, match="recorded nothing"):
            await service.import_history(
                DatasetFromHistory(
                    name="x",
                    reading_ids=["temperature-1"],
                    start=T0 - timedelta(days=2),
                    end=T0 - timedelta(days=1),
                ),
                created_by=None,
            )


@pytest.mark.asyncio
async def test_history_budget_is_checked_against_actual_copied_points(
    dojo_database, monkeypatch
):
    await seed_history(dojo_database)
    monkeypatch.setattr(dataset_module, "MAX_DATASET_POINTS", 10)
    async with dojo_database() as session:
        service = DojoDatasets(session)
        store = service._store_series

        async def store_after_late_arrival(*args):
            async with dojo_database() as writer:
                existing = await writer.scalar(select(Telemetry).limit(1))
                writer.add(
                    Telemetry(
                        reading_id=existing.reading_id,
                        timestamp=T0 + timedelta(seconds=1),
                        value=42,
                    )
                )
                await writer.commit()
            await store(*args)

        monkeypatch.setattr(service, "_store_series", store_after_late_arrival)
        with pytest.raises(ValidationError, match="at most 10"):
            await service.import_history(
                DatasetFromHistory(
                    name="x",
                    reading_ids=["temperature-1"],
                    start=T0,
                    end=T0 + timedelta(hours=1),
                ),
                created_by=None,
            )
        await session.rollback()
    async with dojo_database() as session:
        assert await session.scalar(select(func.count()).select_from(DojoDataset)) == 0


@pytest.mark.asyncio
async def test_change_and_delete_cascade_to_points(dojo_database):
    async with dojo_database() as session:
        view = await DojoDatasets(session).import_csv(
            b"t,a\n1,1\n", CsvImportQuery(name="old"), created_by=None
        )
    async with dojo_database() as session:
        service = DojoDatasets(session)
        changed = await service.change(
            view.id, DatasetChange(name="new", description="Known trip")
        )
        assert (changed.name, changed.description) == ("new", "Known trip")
        await service.remove(view.id)
        assert await session.scalar(select(func.count()).select_from(DojoPoint)) == 0
        with pytest.raises(NotFoundError):
            await service.get(view.id)
        with pytest.raises(NotFoundError):
            await service.points(view.id, view.series[0].id, DatasetPointsQuery())


def dojo_app(sessions):
    return gateway_app(sessions=sessions)


@pytest.mark.asyncio
async def test_routes_upload_csv_for_administrators_only(dojo_database):
    admin = await admin_id(dojo_database)
    async with dojo_database() as session:
        admin_user = await session.get(User, admin)
        service = MemberService(session)
        invitation = await service.invite(
            MemberInvitation(email="member@example.com", role="user"), admin_user
        )
        await service.accept_invitation(invitation["token"], PASSWORD)
    async with dojo_database() as session:
        admin_user = await session.get(User, admin)
        member = await session.scalar(
            select(User).where(User.email == "member@example.com")
        )
    async with asgi_client(dojo_app(dojo_database)) as client:
        denied = await client.get(
            "/v1/dojo/datasets",
            headers={"Authorization": f"Bearer {access_token(member)}"},
        )
        created = await client.post(
            "/v1/dojo/datasets/csv",
            params={"name": "Upload", "filename": "x.csv"},
            content=b"t;a\n2026-03-01T00:00:00Z;1,5\n",
            headers={
                "Authorization": f"Bearer {access_token(admin_user)}",
                "Content-Type": "text/csv",
            },
        )
        invalid = await client.post(
            "/v1/dojo/datasets/csv",
            params={"name": "Upload"},
            content=b"t,a\nsoon,1\n",
            headers={"Authorization": f"Bearer {access_token(admin_user)}"},
        )
    assert denied.status_code == 403
    assert created.status_code == 201, created.text
    assert created.json()["created_by"] == admin
    assert created.json()["series"][0]["name"] == "a"
    assert invalid.status_code == 422
    assert "Line 2" in invalid.json()["detail"]


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
@pytest.mark.parametrize("position", ["header", "row", "quoted"])
def test_csv_record_budget_precedes_field_expansion(delimiter, position):
    from off_key_domain.services.dojo.csv_import import MAX_RECORD_CHARS

    dense = delimiter * (MAX_RECORD_CHARS + 1)
    body = {
        "header": dense,
        "row": f"time{delimiter}a\n1{delimiter}1{dense}\n",
        "quoted": f'time{delimiter}a\n"'
        + ("x\n" * MAX_RECORD_CHARS)
        + f'"{delimiter}1\n',
    }[position]
    with pytest.raises(ValidationError, match="record holds at most"):
        points(body, delimiter=delimiter)


def test_csv_bounds_unused_long_columns_and_handles_quoted_multiline_records():
    with pytest.raises(ValidationError, match="65 columns"):
        points("series,timestamp,value\na,1,2" + "," * 70, layout="long")
    declared, rows = points('time,"sensor,one"\n"2026-03-01\n",2\n')
    assert declared == ["sensor,one"]
    assert rows == [("sensor,one", T0, 2.0)]
    with pytest.raises(ValidationError, match="could not be read"):
        points('time,"unfinished')


async def dataset_and_point_counts(sessions):
    async with sessions() as session:
        return (
            await session.scalar(select(func.count()).select_from(DojoDataset)),
            await session.scalar(select(func.count()).select_from(DojoPoint)),
        )


@pytest.mark.asyncio
async def test_a_retried_history_copy_returns_the_first_dataset(dojo_database):
    await seed_history(dojo_database)
    request = DatasetFromHistory(
        name="Office",
        reading_ids=["temperature-1"],
        end=T0 + timedelta(days=1),
        request_id="5b0c4f4e-7a51-4f43-9d0e-1c2a3b4c5d6e",
    )
    async with dojo_database() as session:
        first = await DojoDatasets(session).import_history(request, created_by=None)
    # The answer was lost; the dialog sends the same request with a later end.
    retry = request.model_copy(update={"end": T0 + timedelta(days=2)})
    async with dojo_database() as session:
        second = await DojoDatasets(session).import_history(retry, created_by=None)
    assert second.id == first.id
    assert await dataset_and_point_counts(dojo_database) == (1, 10)


async def wait_for_a_blocked_insert(sessions):
    """Return once some transaction waits on a lock another one holds."""
    async with sessions() as session:
        for _ in range(500):
            waiting = await session.scalar(
                text("SELECT count(*) FROM pg_locks WHERE NOT granted")
            )
            await session.rollback()
            if waiting:
                return
    raise AssertionError("The retry never waited for the running copy")


@pytest.mark.asyncio
async def test_a_retry_while_the_first_copy_runs_returns_that_copy(
    dojo_database, monkeypatch
):
    await seed_history(dojo_database)
    request = DatasetFromHistory(
        name="Office",
        reading_ids=["temperature-1"],
        end=T0 + timedelta(days=1),
        request_id="0d9c8b7a-6f5e-4d3c-2b1a-0f9e8d7c6b5a",
    )
    claimed, release = asyncio.Event(), asyncio.Event()
    store = DojoDatasets._store_series

    async def store_once_released(self, *args):
        claimed.set()
        await release.wait()
        return await store(self, *args)

    monkeypatch.setattr(DojoDatasets, "_store_series", store_once_released)
    async with dojo_database() as running, dojo_database() as retrying:
        first = asyncio.create_task(
            DojoDatasets(running).import_history(request, created_by=None)
        )
        await claimed.wait()
        retry = asyncio.create_task(
            DojoDatasets(retrying).import_history(request, created_by=None)
        )
        await wait_for_a_blocked_insert(dojo_database)
        release.set()
        made, returned = await first, await retry
        await retrying.commit()
    assert returned.id == made.id
    assert returned.point_count == 10
    assert await dataset_and_point_counts(dojo_database) == (1, 10)


@pytest.mark.asyncio
async def test_a_retried_csv_import_returns_the_first_dataset(dojo_database):
    body = b"time,a\n2026-03-01T00:00:00Z,1\n2026-03-01T00:01:00Z,2\n"
    query = CsvImportQuery(
        name="Pump", request_id="9f8e7d6c-5b4a-4392-8170-6f5e4d3c2b1a"
    )
    async with dojo_database() as session:
        first = await DojoDatasets(session).import_csv(body, query, created_by=None)
    async with dojo_database() as session:
        second = await DojoDatasets(session).import_csv(body, query, created_by=None)
    assert second.id == first.id
    assert await dataset_and_point_counts(dojo_database) == (1, 2)


@pytest.mark.asyncio
async def test_a_request_id_names_one_kind_of_import(dojo_database):
    await seed_history(dojo_database)
    request_id = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    async with dojo_database() as session:
        await DojoDatasets(session).import_csv(
            b"time,a\n2026-03-01T00:00:00Z,1\n",
            CsvImportQuery(name="Pump", request_id=request_id),
            created_by=None,
        )
    async with dojo_database() as session:
        with pytest.raises(ConflictError, match="request id"):
            await DojoDatasets(session).import_history(
                DatasetFromHistory(
                    name="Office",
                    reading_ids=["temperature-1"],
                    end=T0 + timedelta(days=1),
                    request_id=request_id,
                ),
                created_by=None,
            )


async def _collect(chunks) -> str:
    return "".join([chunk async for chunk in chunks])


async def _create_agent_key(sessions, name: str = "Harness") -> tuple[Agent, str]:
    raw = new_agent_key()
    async with sessions() as session:
        agent = Agent(name=name, key_hash=agent_key_digest(raw), key_hint=raw[-4:])
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        return agent, raw


@pytest.mark.asyncio
async def test_csv_export_streams_wide_csv_round_trips_and_replays_locally(
    dojo_database, monkeypatch
):
    monkeypatch.setattr(dataset_module, "EXPORT_BATCH", 2)
    monkeypatch.setattr(dataset_module, "EXPORT_CHUNK_ROWS", 2)
    source_rows = "\n".join(
        f"{(T0 + timedelta(minutes=i)).isoformat()},{10 + i},"
        f"{'' if i % 2 else 100 + i},{20 + (i % 3)},{int(2 <= i <= 3)}"
        for i in range(6)
    )
    async with dojo_database() as session:
        created = await DojoDatasets(session).import_csv(
            f"time,voltage,current,temperature,anomaly\n{source_rows}\n".encode(),
            CsvImportQuery(name="Pump sample", label_column="anomaly"),
            created_by=None,
        )

    async with dojo_database() as session:
        filename, stream = await DojoDatasets(session).export_csv(
            created.id, include_labels=False
        )
        plain_csv = await _collect(stream)
    assert filename == f"dataset-{created.id}.csv"
    plain_rows = list(csv.reader(io.StringIO(plain_csv)))
    assert plain_rows[0] == ["timestamp", "voltage", "current", "temperature"]
    assert len(plain_rows) == 7
    assert plain_rows[1][1:] == ["10.0", "100.0", "20.0"]
    assert plain_rows[2][1:] == ["11.0", "", "21.0"]

    async with dojo_database() as session:
        _, labelled_stream = await DojoDatasets(session).export_csv(
            created.id, include_labels=True
        )
        labelled_csv = await _collect(labelled_stream)
    labelled_rows = list(csv.reader(io.StringIO(labelled_csv)))
    assert labelled_rows[0] == [
        "timestamp",
        "voltage",
        "current",
        "temperature",
        "label",
    ]
    assert [row[-1] for row in labelled_rows[1:]] == ["0", "0", "1", "1", "0", "0"]

    # Round-trip back into Dojo CSV import and directly into off_key_radar.dojo.local.
    async with dojo_database() as session:
        reimported = await DojoDatasets(session).import_csv(
            labelled_csv.encode(),
            CsvImportQuery(name="Round trip", label_column="label"),
            created_by=None,
        )
    assert reimported.point_count == created.point_count
    assert [item.name for item in reimported.series] == [
        "voltage",
        "current",
        "temperature",
    ]
    local_run = replay_csv(quick(), io.StringIO(labelled_csv))
    assert local_run.points == created.point_count
    assert local_run.results > 0

    # Avoid column collision when series are already named "label" or "anomaly".
    async with dojo_database() as session:
        colliding = await DojoDatasets(session).import_csv(
            b"time,label,anomaly,flag\n2026-03-01T00:00:00Z,5,6,1\n",
            CsvImportQuery(name="Collision", label_column="flag"),
            created_by=None,
        )
        _, colliding_stream = await DojoDatasets(session).export_csv(
            colliding.id, include_labels=True
        )
        colliding_rows = list(csv.reader(io.StringIO(await _collect(colliding_stream))))
    assert colliding_rows[0] == ["timestamp", "label", "anomaly", "_label"]
    assert colliding_rows[1][1:] == ["5.0", "6.0", "1"]


@pytest.mark.asyncio
async def test_agent_uploads_exports_and_deletes_csv_but_cannot_hide_labels(
    dojo_database,
):
    await admin_id(dojo_database)
    agent, raw_key = await _create_agent_key(dojo_database, "ExternalHarness")
    agent_headers = {"Authorization": f"Bearer {raw_key}"}

    async with asgi_client(dojo_app(dojo_database)) as client:
        denied_hidden = await client.post(
            "/v1/dojo/datasets/csv",
            params={"name": "Nope", "hide_labels": "true"},
            content=b"time,a\n2026-03-01T00:00:00Z,1\n",
            headers={**agent_headers, "Content-Type": "text/csv"},
        )
        assert denied_hidden.status_code == 403

        uploaded = await client.post(
            "/v1/dojo/datasets/csv",
            params={"name": "Agent upload", "filename": "agent.csv"},
            content=(
                b"time,voltage,current\n"
                b"2026-03-01T00:00:00Z,230.0,4.5\n"
                b"2026-03-01T00:01:00Z,231.0,4.6\n"
            ),
            headers={**agent_headers, "Content-Type": "text/csv"},
        )
        assert uploaded.status_code == 201, uploaded.text
        created = uploaded.json()
        assert created["created_by"] is None
        assert created["created_by_agent"] == agent.name
        assert created["labels_hidden"] is False

        mine = await client.get(
            "/v1/dojo/datasets", params={"mine": "true"}, headers=agent_headers
        )
        assert mine.status_code == 200
        assert [item["id"] for item in mine.json()["items"]] == [created["id"]]

        exported = await client.get(
            f"/v1/dojo/datasets/{created['id']}/csv", headers=agent_headers
        )
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("text/csv")
        assert f"dataset-{created['id']}.csv" in exported.headers["content-disposition"]
        rows = list(csv.reader(io.StringIO(exported.text)))
        assert rows[0] == ["timestamp", "voltage", "current"]
        assert len(rows) == 3

        missing = await client.get(
            "/v1/dojo/datasets/does-not-exist/csv", headers=agent_headers
        )
        assert missing.status_code == 404

        deleted = await client.delete(
            f"/v1/dojo/datasets/{created['id']}", headers=agent_headers
        )
        assert deleted.status_code == 204


@pytest.mark.asyncio
async def test_holdout_dataset_hides_labels_and_metrics_from_agents_everywhere(
    member_database, monkeypatch
):
    set_auth_env(monkeypatch)
    engine, sessions = member_database
    async with engine.begin() as connection:
        await connection.run_sync(create_dojo_tables)
    admin = await bootstrap(sessions)
    async with sessions() as session:
        admin_user = await session.get(User, admin)
        assert admin_user is not None
    _, raw_key = await _create_agent_key(sessions, "EvalAgent")
    member_headers = {"Authorization": f"Bearer {access_token(admin_user)}"}
    agent_headers = {"Authorization": f"Bearer {raw_key}"}

    # Build a 60-point labelled dataset (warm-up is 25 points) with a spike at 45..49.
    csv_lines = ["time,voltage,current,temperature,anomaly"]
    for i in range(60):
        spike = 40.0 if 45 <= i <= 49 else 0.0
        csv_lines.append(
            f"{(T0 + timedelta(minutes=i)).isoformat()},"
            f"{230.0 + (i % 3) + spike},{5.0 + (i % 2) + spike / 4},"
            f"{30.0 + (i % 4) + spike / 5},{int(45 <= i <= 49)}"
        )
    body = ("\n".join(csv_lines) + "\n").encode()
    design = chained(slots=("voltage", "current", "temperature")).model_dump(
        mode="json"
    )

    async with asgi_client(dojo_app(sessions)) as client:
        created = await client.post(
            "/v1/dojo/datasets/csv",
            params={
                "name": "Holdout pump",
                "label_column": "anomaly",
                "hide_labels": "true",
            },
            content=body,
            headers={**member_headers, "Content-Type": "text/csv"},
        )
        assert created.status_code == 201, created.text
        dataset = created.json()
        dataset_id = dataset["id"]
        assert dataset["labels_hidden"] is True
        series_by_name = {item["name"]: item["id"] for item in dataset["series"]}

        # Also check member toggling via PATCH works both ways.
        unhidden = await client.patch(
            f"/v1/dojo/datasets/{dataset_id}",
            json={"labels_hidden": False},
            headers=member_headers,
        )
        assert unhidden.status_code == 200 and unhidden.json()["labels_hidden"] is False
        rehidden = await client.patch(
            f"/v1/dojo/datasets/{dataset_id}",
            json={"labels_hidden": True},
            headers=member_headers,
        )
        assert rehidden.status_code == 200 and rehidden.json()["labels_hidden"] is True

        # Add a pending label as member so pending-labels listing is also tested.
        pending = await client.post(
            f"/v1/dojo/datasets/{dataset_id}/pending-labels",
            json={
                "labels": [
                    {
                        "start_at": (T0 + timedelta(minutes=5)).isoformat(),
                        "end_at": (T0 + timedelta(minutes=6)).isoformat(),
                        "note": "Check me",
                    }
                ],
                "rule": "manual",
            },
            headers=member_headers,
        )
        assert pending.status_code == 201, pending.text

        # Queue a direct run with calibration comparison, a suite, two studies,
        # and an experiment.
        run_resp = await client.post(
            "/v1/dojo/runs",
            json={
                "dataset_id": dataset_id,
                "name": "Direct run",
                "definition": design,
                "bindings": series_by_name,
                "compare_calibration": True,
            },
            headers=member_headers,
        )
        assert run_resp.status_code == 201, run_resp.text
        run_id = run_resp.json()["id"]

        suite_resp = await client.post(
            "/v1/dojo/suites",
            json={"name": "Holdout suite", "dataset_ids": [dataset_id]},
            headers=member_headers,
        )
        assert suite_resp.status_code == 201, suite_resp.text
        suite_id = suite_resp.json()["id"]

        study_a = (
            await client.post(
                "/v1/dojo/studies",
                json={
                    "suite_id": suite_id,
                    "name": "Study A",
                    "definition": design,
                    "bindings": {name: name for name in series_by_name},
                },
                headers=member_headers,
            )
        ).json()["id"]
        study_b = (
            await client.post(
                "/v1/dojo/studies",
                json={
                    "suite_id": suite_id,
                    "name": "Study B",
                    "definition": design,
                    "bindings": {name: name for name in series_by_name},
                },
                headers=member_headers,
            )
        ).json()["id"]

        exp_resp = await client.post(
            "/v1/dojo/experiments",
            json={
                "name": "Holdout exp",
                "suite_ids": [suite_id],
                "designs": [
                    {
                        "name": "Quick",
                        "definition": design,
                        "bindings": {name: name for name in series_by_name},
                    }
                ],
                "grid": {},
            },
            headers=member_headers,
        )
        assert exp_resp.status_code == 201, exp_resp.text
        exp_id = exp_resp.json()["id"]

        # Replay all queued runs with the real DojoWorker.
        worker = DojoWorker(engine, WorkerOptions(worker_id="holdout-worker"))
        while await worker.run_once():
            pass

        # --- Member sees full ground-truth labels and scored metrics ---
        assert (
            len(
                (
                    await client.get(
                        f"/v1/dojo/datasets/{dataset_id}/labels", headers=member_headers
                    )
                ).json()["items"]
            )
            == 1
        )
        assert (
            len(
                (
                    await client.get(
                        f"/v1/dojo/datasets/{dataset_id}/pending-labels",
                        headers=member_headers,
                    )
                ).json()["items"]
            )
            == 1
        )
        member_profile = (
            await client.get(
                f"/v1/dojo/datasets/{dataset_id}/profile", headers=member_headers
            )
        ).json()
        assert member_profile["labels"]["count"] == 1
        member_csv = await client.get(
            f"/v1/dojo/datasets/{dataset_id}/csv",
            params={"include_labels": "true"},
            headers=member_headers,
        )
        assert member_csv.status_code == 200
        assert "1" in [
            row[-1] for row in list(csv.reader(io.StringIO(member_csv.text)))[1:]
        ]
        member_metrics = (
            await client.get(f"/v1/dojo/runs/{run_id}/metrics", headers=member_headers)
        ).json()
        assert member_metrics["labels_total"] == 1
        assert member_metrics["labels_scored"] == 1
        assert len(member_metrics["labels"]) == 1
        assert member_metrics["scores"] is not None
        member_report = (
            await client.get(f"/v1/dojo/runs/{run_id}/report", headers=member_headers)
        ).json()
        assert member_report["labels_hidden"] is False
        assert member_report["metrics"]["labels_scored"] == 1
        member_cal = (
            await client.get(
                f"/v1/dojo/runs/{run_id}/calibration", headers=member_headers
            )
        ).json()
        assert member_cal["labels_total"] == 1
        member_suite = (
            await client.get(f"/v1/dojo/suites/{suite_id}", headers=member_headers)
        ).json()
        assert member_suite["items"][0]["labels"] == 1
        member_study = (
            await client.get(f"/v1/dojo/studies/{study_a}", headers=member_headers)
        ).json()
        assert member_study["totals"]["labels_scored"] == 1
        member_table = (
            await client.get(
                f"/v1/dojo/experiments/{exp_id}/table",
                params={"metric": "detection_rate"},
                headers=member_headers,
            )
        ).json()
        assert member_table["cells"][0]["value"]["mean"] is not None

        # --- Agent cannot read labels, pending labels, metrics, or oracles ---
        agent_ds = (
            await client.get(f"/v1/dojo/datasets/{dataset_id}", headers=agent_headers)
        ).json()
        assert agent_ds["labels_hidden"] is True
        assert (
            await client.get(
                f"/v1/dojo/datasets/{dataset_id}/labels", headers=agent_headers
            )
        ).json()["items"] == []
        assert (
            await client.get(
                f"/v1/dojo/datasets/{dataset_id}/label-suggestions",
                headers=agent_headers,
            )
        ).json()["items"] == []
        assert (
            await client.get(
                f"/v1/dojo/datasets/{dataset_id}/pending-labels", headers=agent_headers
            )
        ).json()["items"] == []
        agent_profile = (
            await client.get(
                f"/v1/dojo/datasets/{dataset_id}/profile", headers=agent_headers
            )
        ).json()
        assert agent_profile["labels"] is None
        agent_series_profile = await client.get(
            f"/v1/dojo/datasets/{dataset_id}/series/{series_by_name['voltage']}/profile",
            headers=agent_headers,
        )
        assert agent_series_profile.status_code == 200

        # Values-only CSV export succeeds for agents; labelled CSV export is 403.
        agent_plain_csv = await client.get(
            f"/v1/dojo/datasets/{dataset_id}/csv", headers=agent_headers
        )
        assert agent_plain_csv.status_code == 200
        assert "label" not in agent_plain_csv.text.splitlines()[0]
        agent_labelled_csv = await client.get(
            f"/v1/dojo/datasets/{dataset_id}/csv",
            params={"include_labels": "true"},
            headers=agent_headers,
        )
        assert agent_labelled_csv.status_code == 403

        # Overlap-oracle mutations are refused for agents on holdout datasets.
        assert (
            await client.post(
                f"/v1/dojo/datasets/{dataset_id}/faults",
                json={
                    "name": "Probe",
                    "faults": [
                        {
                            "kind": "step",
                            "series_id": series_by_name["voltage"],
                            "start_at": (T0 + timedelta(minutes=29)).isoformat(),
                            "end_at": (T0 + timedelta(minutes=31)).isoformat(),
                            "size": 5.0,
                        }
                    ],
                },
                headers=agent_headers,
            )
        ).status_code == 403
        assert (
            await client.post(
                "/v1/dojo/suites/faults",
                json={"name": "Probe suite", "dataset_id": dataset_id},
                headers=agent_headers,
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/v1/dojo/datasets/{dataset_id}/pending-labels",
                json={
                    "labels": [
                        {
                            "start_at": (T0 + timedelta(minutes=29)).isoformat(),
                            "end_at": (T0 + timedelta(minutes=31)).isoformat(),
                            "note": "Probe",
                        }
                    ],
                    "rule": "probe",
                },
                headers=agent_headers,
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/v1/dojo/datasets/{dataset_id}/pending-labels/by-rule",
                json={"condition": "voltage > 250", "note": "Probe"},
                headers=agent_headers,
            )
        ).status_code == 403

        # Label-derived metrics are hidden across runs, reports, calibration,
        # comparison, suites, studies, and experiments.
        agent_metrics = (
            await client.get(f"/v1/dojo/runs/{run_id}/metrics", headers=agent_headers)
        ).json()
        assert agent_metrics["labels_total"] == 0
        assert agent_metrics["labels_scored"] == 0
        assert agent_metrics["labels"] == []
        assert agent_metrics["scores"]["labelled_results"] == 0
        assert agent_metrics["scores"]["pr_auc"] is None
        assert agent_metrics["scores"]["auroc"] is None
        assert agent_metrics["scores"]["vus_pr"] is None
        assert agent_metrics["scores"]["top1_hit"] is None
        assert agent_metrics["diagnostics"] is not None

        agent_report = (
            await client.get(f"/v1/dojo/runs/{run_id}/report", headers=agent_headers)
        ).json()
        assert agent_report["labels_hidden"] is True
        assert agent_report["metrics"]["labels_scored"] == 0
        assert agent_report["metrics"]["labels"] == []
        assert all(
            item["false_alarm"] is None for item in agent_report["alarms"]["listed"]
        )

        agent_cal = (
            await client.get(
                f"/v1/dojo/runs/{run_id}/calibration", headers=agent_headers
            )
        ).json()
        assert agent_cal["labels_total"] == 0
        assert all(method["labels_scored"] == 0 for method in agent_cal["methods"])

        agent_cmp = (
            await client.get(
                f"/v1/dojo/datasets/{dataset_id}/comparison",
                params={"run_ids": run_id},
                headers=agent_headers,
            )
        ).json()
        assert agent_cmp["labels"] == []
        assert agent_cmp["runs"][0]["labels_scored"] == 0

        agent_suite = (
            await client.get(f"/v1/dojo/suites/{suite_id}", headers=agent_headers)
        ).json()
        assert agent_suite["items"][0]["labels"] == 0
        assert all(
            item["totals"]["labels_scored"] == 0 for item in agent_suite["leaderboard"]
        )
        assert all(
            item["totals"]["vus_pr"] is None for item in agent_suite["leaderboard"]
        )

        agent_study = (
            await client.get(f"/v1/dojo/studies/{study_a}", headers=agent_headers)
        ).json()
        assert agent_study["totals"]["labels_scored"] == 0
        assert agent_study["totals"]["vus_pr"] is None
        assert agent_study["items"][0]["metrics"]["labels"] == []

        agent_study_cmp = (
            await client.get(
                f"/v1/dojo/suites/{suite_id}/comparison",
                params={"baseline": study_a, "challenger": study_b},
                headers=agent_headers,
            )
        ).json()
        assert agent_study_cmp["compared"] == 0

        agent_table = (
            await client.get(
                f"/v1/dojo/experiments/{exp_id}/table",
                params={"metric": "detection_rate"},
                headers=agent_headers,
            )
        ).json()
        assert agent_table["cells"][0]["value"]["mean"] is None

        agent_front_resp = await client.get(
            f"/v1/dojo/experiments/{exp_id}/front",
            params=[
                ("objective", "scores.vus_pr:max"),
                ("objective", "false_alarms_per_day:min"),
            ],
            headers=agent_headers,
        )
        assert agent_front_resp.status_code == 200, agent_front_resp.text
        agent_front = agent_front_resp.json()
        assert agent_front["points"][0]["values"][0]["mean"] is None

        agent_export = (
            await client.get(
                f"/v1/dojo/experiments/{exp_id}/export",
                headers=agent_headers,
            )
        ).json()
        assert agent_export["runs"][0]["metrics"]["detection_rate"] is None
        assert agent_export["runs"][0]["metrics"]["scores.vus_pr"] is None
