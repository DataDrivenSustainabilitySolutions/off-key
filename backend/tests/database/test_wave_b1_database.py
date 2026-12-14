"""Live TimescaleDB integration tests for Wave B1 credentials, tokens, and push."""

from datetime import UTC, datetime, timedelta

import pytest
from off_key_core.db.ingest import IngestToken, SourceCredential
from off_key_core.db.models import CollectionState, Telemetry
from off_key_core.db.schema import bootstrap_schema
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.system import (
    SystemChange,
    SystemConnection,
    SystemDocument,
    SystemStream,
)
from off_key_core.schemas.system_collection import SystemCollectionChange
from off_key_core.security.envelope import generate_kek
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.errors import ConflictError
from off_key_domain.services.catalogue.source_credentials import (
    SourceCredentialService,
    SourceCredentialWrite,
    load_db_credentials,
)
from off_key_domain.services.catalogue.system import SystemService
from off_key_domain.services.collection.ingest_tokens import (
    IngestTokenCreate,
    IngestTokenService,
)
from off_key_domain.services.collection.otlp import parse_otlp_metrics_json
from off_key_domain.services.collection.push_ingest import PushIngestService
from off_key_domain.services.collection.push_samples import PushSample
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine


@pytest.mark.asyncio
async def test_wave_b1_encrypted_credentials_and_kek_rotation(disposable_database):
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    kek_v1 = generate_kek()
    kek_v2 = generate_kek()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(bootstrap_schema)

        settings_v1 = SystemLiveSettings(
            CREDENTIAL_ENCRYPTION_KEY=SecretStr(kek_v1),
            SYSTEM_ALLOW_UNRESTRICTED_SOURCES=True,
        )
        async with AsyncSession(engine, expire_on_commit=False) as session:
            svc = SourceCredentialService(session, settings=settings_v1)
            meta = await svc.upsert_credential(
                "plant-mqtt",
                SourceCredentialWrite(
                    protocol="mqtt",
                    kind="userpass",
                    username="collector",
                    password=SecretStr("super-secret-mqtt-pass"),
                ),
                created_by=None,
            )
            assert meta.id == "plant-mqtt"
            assert meta.secret_hint == "••••pass"
            assert meta.needs_rotation is False

            # Ciphertext stored in DB must never contain the plaintext password
            raw_row = await session.get(SourceCredential, "plant-mqtt")
            assert raw_row is not None
            assert b"super-secret-mqtt-pass" not in bytes(raw_row.ciphertext)

            # Save a catalogue referencing this DB credential -> delete must 409
            sys_svc = SystemService(session)
            await sys_svc.save(
                SystemChange(
                    expected_revision=0,
                    document=SystemDocument(
                        connections=[
                            SystemConnection(
                                id="b-1",
                                label="Plant",
                                protocol="mqtt",
                                host="broker.local",
                                credential_ref="plant-mqtt",
                            )
                        ]
                    ),
                ),
                actor="admin@example.com",
            )
            await session.commit()

            with pytest.raises(ConflictError, match="still referenced"):
                await svc.delete_credential("plant-mqtt")

            # Decrypt in memory via load_db_credentials
            loaded = await load_db_credentials(
                session, refs={("mqtt", "plant-mqtt")}, settings=settings_v1
            )
            assert loaded[("mqtt", "plant-mqtt")].password.get_secret_value() == (
                "super-secret-mqtt-pass"
            )

            # Dual-KEK rotation: v2 primary + v1 previous
            settings_v2 = SystemLiveSettings(
                CREDENTIAL_ENCRYPTION_KEY=SecretStr(kek_v2),
                CREDENTIAL_ENCRYPTION_KEY_PREVIOUS=SecretStr(kek_v1),
            )
            svc_v2 = SourceCredentialService(session, settings=settings_v2)
            listed = await svc_v2.list_credentials()
            assert listed[0].needs_rotation is True
            rot = await svc_v2.rotate_kek()
            assert rot.rotated == 1
            assert rot.already_current == 0
            await session.commit()

            # Drop v1 completely -> v2-only still decrypts cleanly!
            settings_v2_only = SystemLiveSettings(
                CREDENTIAL_ENCRYPTION_KEY=SecretStr(kek_v2)
            )
            loaded_after = await load_db_credentials(
                session, refs={("mqtt", "plant-mqtt")}, settings=settings_v2_only
            )
            assert loaded_after[("mqtt", "plant-mqtt")].password.get_secret_value() == (
                "super-secret-mqtt-pass"
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_wave_b1_push_ingest_commit_idempotency_dedup_and_otlp(
    disposable_database,
):
    engine = create_async_engine(
        disposable_database.url.set(drivername="postgresql+asyncpg")
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(bootstrap_schema)

        async with AsyncSession(engine, expire_on_commit=False) as session:
            # 1. Save a push source with an active reading and a paused reading
            sys_svc = SystemService(session)
            snap = await sys_svc.save(
                SystemChange(
                    expected_revision=0,
                    document=SystemDocument(
                        connections=[
                            SystemConnection(
                                id="push-edge", label="Edge Push", protocol="push"
                            )
                        ],
                        streams=[
                            SystemStream(
                                id="r-temp",
                                label="Temp",
                                connection_id="push-edge",
                                topic="edge/temp_c",
                            ),
                            SystemStream(
                                id="r-paused",
                                label="Paused",
                                connection_id="push-edge",
                                topic="edge/paused",
                            ),
                        ],
                    ),
                ),
                actor="admin@example.com",
            )
            await sys_svc.apply_collection(
                SystemCollectionChange(
                    expected_revision=snap.revision,
                    expected_collection_revision=snap.runtime.collection_revision,
                    stream_ids=["r-temp"],
                    policy=CollectionPolicy(mode="original"),
                ),
                actor="admin@example.com",
            )
            # 2. Mint a scoped ingest token
            tok_svc = IngestTokenService(session)
            created = await tok_svc.create_token(
                "push-edge",
                IngestTokenCreate(name="Gateway #1"),
                created_by=None,
            )
            await session.commit()
            token_row = await session.get(IngestToken, created.id)
            assert token_row is not None

            # 3. Push a batch with Idempotency-Key -> durable commit
            push_svc = PushIngestService(session)
            t1 = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
            t2 = t1 + timedelta(seconds=10)
            batch = [
                PushSample(None, "edge/temp_c", 25.5, True, t1.isoformat()),
                PushSample(None, "edge/temp_c", 26.0, True, t2.isoformat()),
                PushSample(None, "edge/paused", 1.0, True, t2.isoformat()),
            ]
            res1 = await push_svc.ingest_batch(
                token_row, batch, idempotency_key="idem-001"
            )
            assert res1.accepted == 2
            assert res1.deduplicated == 0
            assert res1.rejected == 1
            assert res1.idempotency_replayed is False

            # Replay exact same Idempotency-Key -> cached response, zero extra rows
            res2 = await push_svc.ingest_batch(
                token_row, batch, idempotency_key="idem-001"
            )
            assert res2.idempotency_replayed is True
            assert res2.accepted == 2

            # Same Idempotency-Key with different payload -> 409 Conflict
            conflict_batch = [
                PushSample(None, "edge/temp_c", 99.0, True, t2.isoformat())
            ]
            with pytest.raises(ConflictError, match="different payload"):
                await push_svc.ingest_batch(
                    token_row,
                    conflict_batch,
                    idempotency_key="idem-001",
                )

            # Duplicate (reading_id, timestamp) without key -> ON CONFLICT DO NOTHING
            # and older timestamp does not regress collection_state
            res_dup = await push_svc.ingest_batch(
                token_row,
                [PushSample("r-temp", None, 10.0, True, t1.isoformat())],
            )
            assert res_dup.accepted == 0
            assert res_dup.deduplicated == 1

            state = await session.get(CollectionState, "r-temp")
            assert state is not None
            assert state.value == 26.0
            assert state.event_time == t2

            # 4. OTLP JSON metrics commit through the same pipeline
            t3 = t2 + timedelta(seconds=10)
            otlp_samples = parse_otlp_metrics_json(
                {
                    "resourceMetrics": [
                        {
                            "resource": {
                                "attributes": [
                                    {
                                        "key": "service.name",
                                        "value": {"stringValue": "edge"},
                                    }
                                ]
                            },
                            "scopeMetrics": [
                                {
                                    "metrics": [
                                        {
                                            "name": "temp_c",
                                            "gauge": {
                                                "dataPoints": [
                                                    {
                                                        "timeUnixNano": str(
                                                            int(t3.timestamp() * 1e9)
                                                        ),
                                                        "asDouble": 27.25,
                                                    }
                                                ]
                                            },
                                        }
                                    ]
                                }
                            ],
                        }
                    ]
                },
                max_samples=100,
            )
            res_otlp = await push_svc.ingest_batch(token_row, otlp_samples)
            assert res_otlp.accepted == 1

            rows = (
                await session.scalars(
                    select(Telemetry)
                    .where(Telemetry.reading_id == "r-temp")
                    .order_by(Telemetry.log_seq.asc())
                )
            ).all()
            assert [r.value for r in rows] == [25.5, 26.0, 27.25]
            assert rows[0].log_seq < rows[1].log_seq < rows[2].log_seq

            # 5. Revoke token
            await tok_svc.revoke_token("push-edge", created.id)
            await session.commit()
            assert await session.get(IngestToken, created.id) is None
    finally:
        await engine.dispose()
