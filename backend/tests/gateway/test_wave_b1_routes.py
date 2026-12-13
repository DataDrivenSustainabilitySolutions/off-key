"""Gateway tests for Wave B1 ingest token isolation, 413 caps, and 503 backpressure."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from off_key_api_gateway import providers
from off_key_api_gateway.api import access
from off_key_core.auth.ingest_tokens import new_ingest_token
from off_key_core.db.ingest import IngestToken
from off_key_domain.config.system_live import SystemLiveSettings
from off_key_domain.errors import BackpressureError
from off_key_domain.services.collection.push_ingest import PushIngestResponse

from tests.support.gateway import AGENT_KEY, BY_KEY, BY_MEMBER, gateway_app, returning
from tests.support.http import asgi_client


def _fake_token() -> IngestToken:
    return IngestToken(
        id="tok-gw-1",
        connection_id="push-1",
        name="Edge",
        token_hash="hash",
        token_hint="abcd",
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_ingest_token_cannot_call_member_routes_and_member_cannot_call_ingest():
    app = gateway_app()
    ingest_headers = {"Authorization": f"Bearer {new_ingest_token()}"}

    async with asgi_client(app) as client:
        # Ingest token refused on member routes
        r_me = await client.get("/v1/me", headers=ingest_headers)
        assert r_me.status_code == 401
        r_cat = await client.get("/v1/catalogue", headers=ingest_headers)
        assert r_cat.status_code == 401

        # Member JWT and Agent key refused on /v1/ingest and /v1/ingest/otlp
        for bad_headers in (BY_MEMBER, BY_KEY, {}):
            r_ing = await client.post(
                "/v1/ingest", json={"samples": []}, headers=bad_headers
            )
            assert r_ing.status_code == 401
            r_otlp = await client.post(
                "/v1/ingest/otlp", json={"resourceMetrics": []}, headers=bad_headers
            )
            assert r_otlp.status_code == 401
        assert AGENT_KEY  # sanity check fixture imported


@pytest.mark.asyncio
async def test_ingest_route_enforces_413_body_cap_and_503_retry_after():
    mock_service = AsyncMock()
    mock_service.settings = SystemLiveSettings(PUSH_INGEST_MAX_BYTES=1024)
    mock_service.ingest_batch = AsyncMock(
        return_value=PushIngestResponse(accepted=1, deduplicated=0, rejected=0)
    )
    app = gateway_app(
        overrides={
            access.current_ingest_token: returning(_fake_token()),
            providers.get_push_ingest_service: returning(mock_service),
        }
    )

    async with asgi_client(app) as client:
        # Oversized body fails fast with 413 before reaching service
        big = b'{"samples":[{"metric":"a","value":1,"pad":"' + b"x" * 2000 + b'"}]}'
        r_big = await client.post(
            "/v1/ingest",
            content=big,
            headers={"Content-Type": "application/json"},
        )
        assert r_big.status_code == 413
        mock_service.ingest_batch.assert_not_awaited()

        # Valid NDJSON batch succeeds and forwards Idempotency-Key
        r_ndjson = await client.post(
            "/v1/ingest",
            content=b'{"metric":"temp","value":22.5}\n',
            headers={
                "Content-Type": "application/x-ndjson",
                "Idempotency-Key": "batch-42",
            },
        )
        assert r_ndjson.status_code == 200
        assert r_ndjson.json()["accepted"] == 1
        call_kwargs = mock_service.ingest_batch.await_args.kwargs
        assert call_kwargs["idempotency_key"] == "batch-42"

        # BackpressureError translates to 503 + Retry-After header
        mock_service.ingest_batch.side_effect = BackpressureError(
            "Database overloaded", reason="database", retry_after=7
        )
        r_503 = await client.post(
            "/v1/ingest",
            json={"samples": [{"metric": "temp", "value": 1.0}]},
        )
        assert r_503.status_code == 503
        assert r_503.headers["retry-after"] == "7"
