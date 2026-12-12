"""OTLP/HTTP JSON metrics adapter for ExportMetricsServiceRequest payloads."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from ...errors import ValidationError


def _resource_service_name(resource: dict[str, Any]) -> str | None:
    attrs = resource.get("attributes")
    if not isinstance(attrs, list):
        return None
    for attr in attrs:
        if not isinstance(attr, dict) or attr.get("key") != "service.name":
            continue
        val = attr.get("value")
        if isinstance(val, dict) and isinstance(val.get("stringValue"), str):
            name = val["stringValue"].strip()
            if name:
                return name
    return None


def _parse_unix_nano(raw: Any) -> datetime | None:
    if raw is None:
        return None
    try:
        ns = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Invalid OTLP timeUnixNano value") from exc
    if ns <= 0:
        return None
    return datetime.fromtimestamp(ns / 1_000_000_000, tz=UTC)


def _extract_datapoint_value(point: dict[str, Any]) -> float | None:
    if "asDouble" in point and point["asDouble"] is not None:
        raw = point["asDouble"]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValidationError("Invalid OTLP asDouble value")
        return float(raw)
    if "asInt" in point and point["asInt"] is not None:
        raw = point["asInt"]
        if isinstance(raw, bool):
            raise ValidationError("Invalid OTLP asInt value")
        try:
            return float(int(raw))
        except (TypeError, ValueError) as exc:
            raise ValidationError("Invalid OTLP asInt value") from exc
    return None


def _iter_metric_samples(
    metric: dict[str, Any], service_name: str | None
) -> Iterator[dict[str, Any]]:
    name = metric.get("name")
    if not isinstance(name, str) or not name.strip():
        return
    clean_name = name.strip()
    container = metric.get("gauge") or metric.get("sum")
    if not isinstance(container, dict):
        return
    data_points = container.get("dataPoints")
    if not isinstance(data_points, list):
        return
    for point in data_points:
        if not isinstance(point, dict):
            continue
        value = _extract_datapoint_value(point)
        if value is None:
            continue
        sample: dict[str, Any] = {"metric": clean_name, "value": value}
        if service_name:
            sample["service_name"] = service_name
        timestamp = _parse_unix_nano(point.get("timeUnixNano"))
        if timestamp is not None:
            sample["timestamp"] = timestamp
        yield sample


def _iter_resource_samples(resource_metric: dict[str, Any]) -> Iterator[dict[str, Any]]:
    service_name = _resource_service_name(resource_metric.get("resource") or {})
    scope_metrics = resource_metric.get("scopeMetrics")
    if not isinstance(scope_metrics, list):
        return
    for scope in scope_metrics:
        if not isinstance(scope, dict):
            continue
        metrics = scope.get("metrics")
        if not isinstance(metrics, list):
            continue
        for metric in metrics:
            if isinstance(metric, dict):
                yield from _iter_metric_samples(metric, service_name)


def parse_otlp_metrics_json(
    payload: dict[str, Any], *, max_samples: int
) -> list[dict[str, Any]]:
    """Flatten an OTLP/HTTP JSON ExportMetricsServiceRequest into push sample dicts."""
    if not isinstance(payload, dict):
        raise ValidationError("OTLP payload must be a JSON object")
    resource_metrics = payload.get("resourceMetrics")
    if not isinstance(resource_metrics, list):
        raise ValidationError("OTLP payload must include a 'resourceMetrics' array")

    samples: list[dict[str, Any]] = []
    for rm in resource_metrics:
        if not isinstance(rm, dict):
            continue
        for sample in _iter_resource_samples(rm):
            samples.append(sample)
            if len(samples) > max_samples:
                raise ValidationError(f"Batch exceeds maximum of {max_samples} samples")
    return samples
