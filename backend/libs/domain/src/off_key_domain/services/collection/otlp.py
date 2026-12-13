"""OTLP/HTTP JSON metrics adapter for ExportMetricsServiceRequest payloads."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from ...errors import ValidationError

_DELTA_TEMPORALITY = {1, "1", "AGGREGATION_TEMPORALITY_DELTA"}
_CUMULATIVE_TEMPORALITY = {2, "2", "AGGREGATION_TEMPORALITY_CUMULATIVE"}
_UNSUPPORTED_METRIC_FIELDS = ("histogram", "exponentialHistogram", "summary")


def _extract_attr_scalar(raw_val: Any) -> str | None:
    if not isinstance(raw_val, dict):
        return None
    if isinstance(raw_val.get("stringValue"), str):
        val = raw_val["stringValue"].strip()
        return val if val else None
    if "intValue" in raw_val and raw_val["intValue"] is not None:
        return str(raw_val["intValue"]).strip()
    if "doubleValue" in raw_val and raw_val["doubleValue"] is not None:
        return str(raw_val["doubleValue"]).strip()
    if "boolValue" in raw_val and isinstance(raw_val["boolValue"], bool):
        return "true" if raw_val["boolValue"] else "false"
    return None


def _extract_attributes(raw_attrs: Any) -> dict[str, str]:
    if not isinstance(raw_attrs, list):
        return {}
    result: dict[str, str] = {}
    for attr in raw_attrs:
        if not isinstance(attr, dict):
            continue
        key = attr.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        scalar = _extract_attr_scalar(attr.get("value"))
        if scalar is not None:
            result[key.strip()] = scalar
    return result


def _resource_identity(resource: dict[str, Any]) -> tuple[str | None, str | None]:
    attrs = _extract_attributes(resource.get("attributes"))
    service_name = attrs.get("service.name")
    instance = attrs.get("service.instance.id") or attrs.get("host.name")
    return service_name, instance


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


def _build_series_key(
    clean_name: str,
    service_name: str | None,
    instance: str | None,
    point_attrs: dict[str, str],
) -> str:
    parts = [part for part in (service_name, instance, clean_name) if part]
    base = "/".join(parts)
    if not point_attrs:
        return base
    rendered = ",".join(f"{k}={point_attrs[k]}" for k in sorted(point_attrs))
    return f"{base}{{{rendered}}}"


def _sum_temporality_supported(sum_obj: dict[str, Any]) -> bool:
    temporality = sum_obj.get("aggregationTemporality")
    if temporality in _DELTA_TEMPORALITY:
        return True
    if temporality in _CUMULATIVE_TEMPORALITY:
        return sum_obj.get("isMonotonic") is False
    return False


def _iter_datapoint_rejections(
    clean_name: str,
    container: Any,
    reason: str,
) -> Iterator[dict[str, Any]]:
    data_points = container.get("dataPoints") if isinstance(container, dict) else None
    count = len(data_points) if isinstance(data_points, list) and data_points else 1
    for _ in range(count):
        yield {"metric": clean_name, "_rejection_reason": reason}


def _select_metric_container(
    metric: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None, Any]:
    if isinstance(metric.get("gauge"), dict):
        return metric["gauge"], None, None
    if isinstance(metric.get("sum"), dict):
        container = metric["sum"]
        if not _sum_temporality_supported(container):
            return None, "unsupported_sum_temporality", container
        return container, None, None
    for unsupported in _UNSUPPORTED_METRIC_FIELDS:
        if unsupported in metric:
            return None, "unsupported_metric_type", metric.get(unsupported)
    return None, None, None


def _build_point_sample(
    clean_name: str,
    point: dict[str, Any],
    service_name: str | None,
    instance: str | None,
) -> dict[str, Any] | None:
    value = _extract_datapoint_value(point)
    if value is None:
        return None
    point_attrs = _extract_attributes(point.get("attributes"))
    series_key = _build_series_key(clean_name, service_name, instance, point_attrs)
    sample: dict[str, Any] = {
        "metric": clean_name,
        "otlp_series_key": series_key,
        "value": value,
    }
    if service_name and not instance and not point_attrs:
        sample["service_name"] = service_name
    timestamp = _parse_unix_nano(point.get("timeUnixNano"))
    if timestamp is not None:
        sample["timestamp"] = timestamp
    return sample


def _iter_metric_samples(
    metric: dict[str, Any],
    service_name: str | None,
    instance: str | None,
) -> Iterator[dict[str, Any]]:
    name = metric.get("name")
    if not isinstance(name, str) or not name.strip():
        return
    clean_name = name.strip()

    container, rejection, rejected_container = _select_metric_container(metric)
    if rejection is not None:
        yield from _iter_datapoint_rejections(clean_name, rejected_container, rejection)
        return
    if container is None:
        return

    data_points = container.get("dataPoints")
    if not isinstance(data_points, list):
        return
    for point in data_points:
        if not isinstance(point, dict):
            continue
        sample = _build_point_sample(clean_name, point, service_name, instance)
        if sample is not None:
            yield sample


def _iter_resource_samples(resource_metric: dict[str, Any]) -> Iterator[dict[str, Any]]:
    service_name, instance = _resource_identity(resource_metric.get("resource") or {})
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
                yield from _iter_metric_samples(metric, service_name, instance)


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
