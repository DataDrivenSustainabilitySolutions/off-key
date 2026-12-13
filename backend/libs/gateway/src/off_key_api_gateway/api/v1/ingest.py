"""Batched HTTP push ingestion (`POST /v1/ingest` and `POST /v1/ingest/otlp`).

Authenticated strictly by a source-scoped ingest token (`offkey_ingest_...`).
Returns 200 OK only after durable commit to TimescaleDB.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, Request
from off_key_core.db.models import IngestToken
from off_key_domain.errors import PayloadTooLargeError, ValidationError
from off_key_domain.services.collection.otlp import parse_otlp_metrics_json
from off_key_domain.services.collection.push_ingest import (
    PushIngestResponse,
    PushIngestService,
)
from off_key_domain.services.collection.push_samples import PushItem, parse_push_item

from ...providers import get_push_ingest_service
from ..access import current_ingest_token
from ..errors import DomainErrorRoute

router = APIRouter(route_class=DomainErrorRoute)


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    """Read request body incrementally and abort with 413 once max_bytes is exceeded."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise PayloadTooLargeError(
                    f"Request body exceeds limit of {max_bytes} bytes."
                )
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(
                f"Request body exceeds limit of {max_bytes} bytes."
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_ndjson_body(raw: bytes) -> list[object]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError("Request body must be valid UTF-8.") from exc
    samples: list[object] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Invalid JSON on NDJSON line {lineno}.") from exc
        if not isinstance(obj, dict):
            raise ValidationError(f"NDJSON line {lineno} must be a JSON object.")
        samples.append(obj)
    return samples


def _parse_json_body(
    raw: bytes, header_idempotency_key: str | None
) -> tuple[list[object], str | None]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("Request body must be valid UTF-8 JSON.") from exc
    if isinstance(payload, list):
        return payload, header_idempotency_key
    if not isinstance(payload, dict):
        raise ValidationError(
            "JSON body must be an object with 'samples' or a JSON array of samples."
        )
    samples_field = payload.get("samples")
    if not isinstance(samples_field, list):
        raise ValidationError("JSON body must include a 'samples' array.")
    body_key = payload.get("idempotency_key")
    if body_key is not None and not isinstance(body_key, str):
        raise ValidationError("idempotency_key must be a string.")
    return samples_field, header_idempotency_key or body_key


def _parse_push_body(
    raw: bytes,
    content_type: str,
    *,
    header_idempotency_key: str | None,
) -> tuple[list[PushItem], str | None]:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in {"application/x-ndjson", "application/ndjson"}:
        samples, key = _parse_ndjson_body(raw), header_idempotency_key
    elif media_type in {"", "application/json"}:
        samples, key = _parse_json_body(raw, header_idempotency_key)
    else:
        raise ValidationError(
            "Unsupported Content-Type. Use application/json or application/x-ndjson."
        )
    return [parse_push_item(sample) for sample in samples], key


@router.post("", response_model=PushIngestResponse)
async def push_ingest_batch(
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    token: IngestToken = Depends(current_ingest_token),
    service: PushIngestService = Depends(get_push_ingest_service),
):
    """Ingest a batch of readings (JSON or NDJSON) for the token's push source.

    Returns 200 OK strictly after durable commit to PostgreSQL. Returns 503 with
    `Retry-After` under database outages or backpressure.
    """
    raw = await _read_bounded_body(request, service.settings.PUSH_INGEST_MAX_BYTES)
    samples, effective_key = _parse_push_body(
        raw,
        request.headers.get("content-type", "application/json"),
        header_idempotency_key=idempotency_key,
    )
    return await service.ingest_batch(token, samples, idempotency_key=effective_key)


@router.post("/otlp", response_model=PushIngestResponse)
async def push_ingest_otlp_metrics(
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    token: IngestToken = Depends(current_ingest_token),
    service: PushIngestService = Depends(get_push_ingest_service),
):
    """Ingest OTLP/HTTP JSON metrics (ExportMetricsServiceRequest) for a push source."""
    raw = await _read_bounded_body(request, service.settings.PUSH_INGEST_MAX_BYTES)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("OTLP body must be valid UTF-8 JSON.") from exc
    samples = parse_otlp_metrics_json(
        payload, max_samples=service.settings.PUSH_INGEST_MAX_BATCH_SIZE
    )
    return await service.ingest_batch(token, samples, idempotency_key=idempotency_key)
