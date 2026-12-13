"""Ledger migrations and stored credentials against live PostgreSQL/TimescaleDB."""

from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aberration_core.roles import (
    wait_and_apply_migrations,
    wait_and_verify_migrations,
)
from off_key_core.db.migrate import (
    apply_migrations,
    migration_files,
    migration_status,
    verify_migrations,
)
from off_key_core.db.system import SystemCollectionConfiguration, SystemConfiguration
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.system import SystemConnection, SystemDocument, SystemStream
from off_key_core.schemas.system_collection import SystemCollectionDefinition
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.services.catalogue.source_credentials import (
    SourceCredentialService,
    SourceCredentialWrite,
)
from off_key_domain.services.catalogue.system_collection import SystemCollectionService
from off_key_domain.services.collection import collector as collector_module
from off_key_domain.services.collection.collector import (
    CREDENTIAL_REFRESH_CHANNEL,
    SystemCollector,
)
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.postgres


@pytest.mark.asyncio
async def test_core_migrate_initializes_ledger_and_upgrades_cleanly(
    disposable_database,
):
    """wait_and_apply_migrations records the full ledger and upgrades pending SQL."""
    with patch("aberration_core.roles.get_engine", return_value=disposable_database):
        await wait_and_apply_migrations(max_retries=1, delay=0)

    with disposable_database.connect() as conn:
        status = migration_status(conn)
        assert status["fresh"] is False
        assert status["pending"] == []
        assert "000_baseline.sql" in status["applied"]
        verify_migrations(conn)

    # Simulate an older release by adding a synthetic pending SQL migration and
    # verifying wait_and_apply_migrations applies it transactionally.
    extended = dict(migration_files())
    extended["999_synthetic_upgrade.sql"] = (
        "CREATE TABLE IF NOT EXISTS _upgrade_marker (id integer PRIMARY KEY);"
    )
    with (
        patch("aberration_core.roles.get_engine", return_value=disposable_database),
        patch("off_key_core.db.migrate.migration_files", return_value=extended),
    ):
        await wait_and_apply_migrations(max_retries=1, delay=0)

    with disposable_database.connect() as conn:
        verified = verify_migrations(conn, extended)
        assert "999_synthetic_upgrade.sql" in verified["applied"]
        exists = conn.scalar(text("SELECT to_regclass('_upgrade_marker')"))
        assert exists is not None


@pytest.mark.asyncio
async def test_a_verifying_start_refuses_an_unmigrated_database_and_changes_nothing(
    disposable_database,
):
    """Production's core start leaves migrating to the fenced release job."""
    with (
        patch("aberration_core.roles.get_engine", return_value=disposable_database),
        pytest.raises(ValueError, match="migration ledger is missing"),
    ):
        await wait_and_verify_migrations(max_retries=1, delay=0)
    with disposable_database.connect() as conn:
        assert migration_status(conn)["fresh"] is True

    with disposable_database.begin() as conn:
        apply_migrations(conn)
    extended = dict(migration_files())
    extended["999_pending.sql"] = "CREATE TABLE _pending_marker (id integer);"
    with (
        patch("aberration_core.roles.get_engine", return_value=disposable_database),
        patch("off_key_core.db.migrate.migration_files", return_value=extended),
        pytest.raises(ValueError, match="not been fully applied"),
    ):
        await wait_and_verify_migrations(max_retries=1, delay=0)
    with disposable_database.connect() as conn:
        assert conn.scalar(text("SELECT to_regclass('_pending_marker')")) is None

    with patch("aberration_core.roles.get_engine", return_value=disposable_database):
        verified = await wait_and_verify_migrations(max_retries=1, delay=0)
    assert verified["pending"] == []


@pytest.mark.asyncio
async def test_credential_upsert_notifies_and_reloads_live_collector(
    disposable_database, monkeypatch
):
    """Updating a DB credential notifies Postgres and refreshes live workers."""
    with disposable_database.begin() as conn:
        apply_migrations(conn)

    kek = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")
    settings = SystemLiveSettings(
        CREDENTIAL_ENCRYPTION_KEY=SecretStr(kek),
        SYSTEM_LIVE_ALLOWED_HOSTS=["broker.example"],
    )
    async_engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)

    created_workers: list[SimpleNamespace] = []

    class _FakeWorker:
        def __init__(
            self, connection, topics, credential, on_message, on_state, proxy=None
        ):
            self.connection = connection
            self.credential = credential
            self.stopped = False
            created_workers.append(self)

        def start(self):
            pass

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(collector_module, "LiveMqttWorker", _FakeWorker)

    try:
        # Seed saved system + collection referencing mqtt credential 'plant-mqtt'.
        doc = SystemDocument(
            connections=[
                SystemConnection(
                    id="b1",
                    label="Plant MQTT",
                    protocol="mqtt",
                    host="broker.example",
                    credential_ref="plant-mqtt",
                )
            ],
            streams=[
                SystemStream(
                    id="r1",
                    label="Temp",
                    connection_id="b1",
                    topic="plant/temp",
                    value_type="number",
                )
            ],
        )
        definition = SystemCollectionService.project(
            doc, SystemCollectionDefinition(document=SystemDocument(), bindings={})
        )
        definition.document.streams[0].policy = CollectionPolicy(mode="original")

        async with sessions() as session:
            creds = SourceCredentialService(session, settings=settings)
            await creds.upsert_credential(
                "plant-mqtt",
                SourceCredentialWrite(
                    protocol="mqtt",
                    kind="userpass",
                    username="reader",
                    password=SecretStr("secret-v1"),
                ),
                created_by=None,
            )
            session.add(
                SystemConfiguration(
                    id=1,
                    revision=1,
                    document=doc.model_dump(mode="json"),
                    updated_by="test",
                )
            )
            session.add(
                SystemCollectionConfiguration(
                    id=1,
                    revision=1,
                    document=definition.model_dump(mode="json"),
                    updated_by="test",
                )
            )
            await session.commit()

        # Listen for NOTIFY on CREDENTIAL_REFRESH_CHANNEL and verify delivery.
        notified: list[str] = []
        notified_event = asyncio.Event()

        async with async_engine.connect() as listener_conn:
            raw = (await listener_conn.get_raw_connection()).driver_connection

            def on_notify(_c, _pid, _channel, payload):
                notified.append(payload)
                notified_event.set()

            await raw.add_listener(CREDENTIAL_REFRESH_CHANNEL, on_notify)
            try:
                collector = SystemCollector(settings=settings, session_factory=sessions)
                await collector.writer.start()
                try:
                    row = SimpleNamespace(
                        revision=1, document=definition.model_dump(mode="json")
                    )
                    await collector._reconcile_row(row)
                    assert len(created_workers) == 1
                    assert (
                        created_workers[0].credential.password.get_secret_value()
                        == "secret-v1"
                    )

                    # Update credential in Postgres without bumping catalogue revision.
                    async with sessions() as session:
                        creds = SourceCredentialService(session, settings=settings)
                        await creds.upsert_credential(
                            "plant-mqtt",
                            SourceCredentialWrite(
                                protocol="mqtt",
                                kind="userpass",
                                username="reader",
                                password=SecretStr("secret-v2"),
                            ),
                            created_by=None,
                        )
                        await session.commit()

                    await asyncio.wait_for(notified_event.wait(), timeout=5.0)
                    assert notified == ["mqtt:plant-mqtt"]

                    reconnected = await collector.refresh_credentials()
                    assert reconnected == ["b1"]
                    assert created_workers[0].stopped is True
                    assert len(created_workers) == 2
                    assert (
                        created_workers[1].credential.password.get_secret_value()
                        == "secret-v2"
                    )
                finally:
                    await collector.writer.stop(drain=False)
            finally:
                await raw.remove_listener(CREDENTIAL_REFRESH_CHANNEL, on_notify)
    finally:
        await async_engine.dispose()
