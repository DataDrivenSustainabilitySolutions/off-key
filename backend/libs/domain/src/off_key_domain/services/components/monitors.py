"""Start live or shadow monitors running pinned `aberration.graph/1` graphs."""

import asyncio
import contextlib
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from off_key_core.components import (
    graph_remote_models,
    is_host_builtin,
    lookup_host_builtin,
)
from off_key_core.db.collection_runtime import read_collection_runtime
from off_key_core.db.components import ComponentPromotion, LibraryComponent
from off_key_core.db.models import Agent, User
from off_key_core.schemas.components import (
    ComponentGraphExecutionConfig,
    ComponentGraphMonitorCreate,
    ComponentGraphMonitorStarted,
)
from off_key_core.schemas.pipelines import BoundInput
from off_key_core.schemas.radar import RadarStartConfig, validate_service_name
from off_key_core.utils.forecast_client import (
    ForecastClientSettings,
    ForecastServiceError,
    inference_router,
)
from off_key_core.utils.mqtt_topics import derive_monitoring_sensor_keys
from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import ValidationError
from ..orchestration.radar import RadarOrchestrationService
from ..pipelines import history

COMPONENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
LIVE_STAGES = ("reviewed", "live")
SHADOW_STAGES = ("tested", "reviewed", "live")


def _graph_input_width(entry: Any) -> tuple[str, int]:
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        raise ValidationError("Each graph input must declare a string 'id'")
    input_id = entry["id"]
    if isinstance(entry.get("readings"), list):
        width = len(entry["readings"])
    elif isinstance(entry.get("reading"), dict):
        width = 1
    else:
        raise ValidationError(
            f"Graph input {input_id!r} must declare 'reading' or 'readings'"
        )
    if width < 1:
        raise ValidationError(f"Graph input {input_id!r} must have width >= 1")
    return input_id, width


def _graph_inputs(graph: dict[str, Any]) -> list[tuple[str, int]]:
    if graph.get("format") != "aberration.graph/1":
        raise ValidationError("Component graph format must be 'aberration.graph/1'")
    inputs = graph.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise ValidationError("Component graph must declare at least one input")
    return [_graph_input_width(entry) for entry in inputs]


def _validate_graph_inputs(
    graph: dict[str, Any], bindings: dict[str, list[str]]
) -> list[tuple[str, int]]:
    expected = _graph_inputs(graph)
    expected_ids = {input_id for input_id, _ in expected}
    provided_ids = set(bindings)
    if expected_ids != provided_ids:
        raise ValidationError(
            f"Bindings must match graph inputs exactly: expected "
            f"{sorted(expected_ids)}, got {sorted(provided_ids)}"
        )
    for input_id, width in expected:
        if len(bindings[input_id]) != width:
            raise ValidationError(
                f"Graph input {input_id!r} expects {width} reading(s), "
                f"got {len(bindings[input_id])}"
            )
    return expected


def _required_graph_nodes(graph: dict[str, Any]) -> dict[str, str]:
    nodes = graph.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValidationError("Component graph must declare at least one node")
    needed: dict[str, str] = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValidationError("Each component graph node must be an object")
        spec = node.get("component")
        digest = node.get("digest")
        if not isinstance(spec, str) or "@" not in spec:
            raise ValidationError(f"Invalid component specifier: {spec!r}")
        name = spec.split("@", 1)[0]
        if not COMPONENT_NAME_RE.match(name):
            raise ValidationError(f"Invalid component name: {name!r}")
        if not isinstance(digest, str) or not DIGEST_RE.match(digest):
            raise ValidationError(
                f"Component {name!r} must carry a pinned sha256 digest"
            )
        previous = needed.get(name)
        if previous is not None and previous != digest:
            raise ValidationError(
                f"Component {name!r} is referenced with conflicting digests"
            )
        needed[name] = digest
    return needed


def _has_local_artifact(fallback_dir: Path | None, name: str, digest: str) -> bool:
    if fallback_dir is None:
        return False
    path = fallback_dir / f"{name}.wasm"
    if not path.is_file():
        return False
    actual = f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
    return actual == digest


def resolve_inference_urls() -> tuple[str, str]:
    settings = ForecastClientSettings()
    primary = (
        settings.FORECAST_API_URL or os.environ.get("TACTIC_FORECAST_API_URL", "")
    ).strip()
    gpu = settings.GPU_INFERENCE_API_URL.strip()
    return primary, gpu


async def ensure_remote_models(
    graph: dict[str, Any],
    primary_url: str,
    *,
    gpu_url: str = "",
    fail_if_pending: bool = False,
) -> list[str]:
    """Ensure remote checkpoints are offered and start downloads if missing."""
    requested = graph_remote_models(graph)
    if not requested:
        return []
    client = inference_router(url=primary_url, gpu_url=gpu_url, timeout=3.0)
    try:
        available = await asyncio.to_thread(client.models)
    except ForecastServiceError:
        return []
    by_id = {item.id: item for item in available}
    pending: list[str] = []
    for model_id in requested:
        info = by_id.get(model_id)
        if info is None:
            raise ValidationError(
                f"Inference service does not offer model {model_id!r}."
            )
        if info.status in {"not_downloaded", "failed"}:
            with contextlib.suppress(ForecastServiceError):
                await asyncio.to_thread(client.request_download, model_id)
            pending.append(model_id)
        elif info.status == "downloading":
            pending.append(model_id)
    if fail_if_pending and pending:
        names = ", ".join(pending)
        raise ValidationError(
            f"Downloading weights for {names} on the model inference service. "
            "Retry replay once the download finishes."
        )
    return pending


async def _verify_graph_components(
    session: AsyncSession,
    graph: dict[str, Any],
    *,
    shadow: bool,
    fallback_dir: Path | None = None,
) -> list[str]:
    needed = _required_graph_nodes(graph)
    pending_models: list[str] = []
    if graph_remote_models(graph):
        primary_url, gpu_url = resolve_inference_urls()
        if not primary_url and not gpu_url:
            raise ValidationError(
                "This graph uses a host-backed model, but FORECAST_API_URL "
                "(or GPU_INFERENCE_API_URL) is not configured."
            )
        pending_models = await ensure_remote_models(
            graph, primary_url, gpu_url=gpu_url, fail_if_pending=False
        )
    live_approved = exists(
        select(ComponentPromotion.id).where(
            ComponentPromotion.component_id == LibraryComponent.id,
            ComponentPromotion.to_stage == "reviewed",
            ComponentPromotion.target == "live",
            ComponentPromotion.state == "approved",
        )
    )
    for name, digest in needed.items():
        if lookup_host_builtin(name) is not None:
            if is_host_builtin(name, digest):
                continue
            raise ValidationError(
                f"Host built-in component {name!r} digest mismatch: {digest}"
            )
        if _has_local_artifact(fallback_dir, name, digest):
            continue
        stage_condition = (
            LibraryComponent.stage.in_(SHADOW_STAGES)
            if shadow
            else or_(
                LibraryComponent.stage == "live",
                (LibraryComponent.stage == "reviewed") & live_approved,
            )
        )
        stmt = (
            select(LibraryComponent.id)
            .where(
                LibraryComponent.name == name,
                LibraryComponent.wasm_digest == digest,
                LibraryComponent.build_state == "built",
                stage_condition,
                LibraryComponent.wasm.is_not(None),
            )
            .limit(1)
        )
        found = (await session.execute(stmt)).scalar_one_or_none()
        if found is None:
            if shadow:
                raise ValidationError(
                    f"Component {name!r} ({digest}) must be built and promoted to "
                    "tested before starting a shadow monitor"
                )
            raise ValidationError(
                f"Component {name!r} ({digest}) must be built and promoted to "
                "reviewed for live before starting a live monitor"
            )
    return pending_models


async def start_component_graph_monitor(
    session: AsyncSession,
    request: ComponentGraphMonitorCreate,
    *,
    caller: User | Agent | None = None,
    orchestrator: RadarOrchestrationService | None = None,
    fallback_dir: Path | None = None,
) -> ComponentGraphMonitorStarted:
    """Validate a pinned component graph + reading bindings and start it in RADAR."""
    try:
        display_name = validate_service_name(request.display_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    expected_inputs = _validate_graph_inputs(request.graph, request.bindings)
    resolved_fallback = (
        fallback_dir
        if fallback_dir is not None
        else Path(os.environ.get("COMPONENT_LIBRARY_DIR", "components/dist"))
    )
    pending_models = await _verify_graph_components(
        session,
        request.graph,
        shadow=request.shadow,
        fallback_dir=resolved_fallback,
    )

    snapshot = await read_collection_runtime(session)
    readings = {
        stream.definition.id: stream
        for stream in snapshot.catalog.streams(selected_only=True)
        if stream.value_type == "number"
    }
    ordered_reading_ids: list[str] = []
    seen_readings: set[str] = set()
    for input_id, _ in expected_inputs:
        for reading_id in request.bindings[input_id]:
            if reading_id not in seen_readings:
                seen_readings.add(reading_id)
                ordered_reading_ids.append(reading_id)

    missing = [rid for rid in ordered_reading_ids if rid not in readings]
    if missing:
        raise ValidationError(
            f"Record these readings as numbers first: {', '.join(missing)}"
        )
    chosen = [readings[rid] for rid in ordered_reading_ids]
    if len({stream.charger_id for stream in chosen}) != 1:
        raise ValidationError(
            "Monitor the readings of one device, or broker readings without a "
            "device, together"
        )

    topics = [stream.accepted_topic for stream in chosen]
    sensor_keys = derive_monitoring_sensor_keys(topics, sensor_key_strategy="leaf")
    key_by_reading = dict(zip(ordered_reading_ids, sensor_keys, strict=True))

    bound_inputs = [
        BoundInput(
            slot_id=reading_id,
            reading_id=reading_id,
            entity_id=stream.charger_id or "",
            input_key=key_by_reading[reading_id],
            accepted_topic=stream.accepted_topic,
            value_type="number",
            unit=getattr(stream.definition, "unit", None),
        )
        for reading_id, stream in zip(ordered_reading_ids, chosen, strict=True)
    ]
    input_lanes = {
        input_id: [key_by_reading[rid] for rid in request.bindings[input_id]]
        for input_id, _ in expected_inputs
    }
    graph_cfg = ComponentGraphExecutionConfig(
        graph=request.graph,
        bindings=bound_inputs,
        input_lanes=input_lanes,
        max_stale_ms=request.max_stale_ms,
        fuel=request.fuel,
    )
    start_cfg = RadarStartConfig(
        service_name=display_name,
        display_name=display_name,
        topics=topics,
        component_graph=graph_cfg,
        shadow=request.shadow,
    )
    service = await (
        orchestrator or RadarOrchestrationService(session)
    ).create_radar_service(start_cfg)
    if caller is not None:
        history.record(
            session,
            service.id,
            "started",
            caller,
            shadow=request.shadow,
        )
        await session.commit()
    return ComponentGraphMonitorStarted(
        monitor_id=service.id,
        display_name=display_name,
        reading_ids=ordered_reading_ids,
        shadow=request.shadow,
        stage=service.operational_stage or "starting",
        pending_models=pending_models,
    )
