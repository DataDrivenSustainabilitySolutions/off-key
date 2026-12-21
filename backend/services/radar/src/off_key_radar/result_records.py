"""Project detector results into database records without database I/O."""

import logging
import math
from dataclasses import dataclass
from typing import Any

from off_key_core.schemas.pipelines import MAX_DETECTORS
from off_key_core.utils.numbers import finite_float

from .models import (
    AnomalyResult,
    inference_key,
    is_inference,
    strategy_context_key,
)

logger = logging.getLogger(__name__)
VALUE_TYPES = {
    "static_conformal": "conformal_pvalue",
    "adaptive_stream": "anomaly_score",
    "component_graph": "anomaly_score",
}


def _strategy(result: AnomalyResult) -> str:
    strategy = strategy_context_key(result.context)
    if strategy is None:
        raise ValueError("Result carries no detector context")
    return strategy


def _nonnegative_int(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        return 0
    return max(value, 0)


def _optional_nonnegative_int(value: Any) -> int | None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return None
    return value


MAX_STORED_INPUTS = 64
"""The most features of one detector an evidence row keeps."""


def _normalize_attributions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value[:MAX_STORED_INPUTS]:
        if not isinstance(item, dict):
            continue
        target = item.get("target")
        score = finite_float(item.get("score"))
        share = finite_float(item.get("share"))
        if not isinstance(target, str) or score is None or share is None:
            continue
        out.append(
            {
                "target": target[:120],
                "score": max(0.0, score),
                "share": min(max(share, 0.0), 1.0),
            }
        )
    return out


def _normalize_detector_results(value: Any) -> list[dict[str, Any]]:
    """Each combined detector's score, surprise, and optional attributions."""
    if not isinstance(value, list):
        return []
    results: list[dict[str, Any]] = []
    for candidate in value[:MAX_DETECTORS]:
        if not isinstance(candidate, dict) or not isinstance(
            candidate.get("detector_id"), str
        ):
            continue
        entry: dict[str, Any] = {
            "detector_id": candidate["detector_id"][:100],
            "score": finite_float(candidate.get("score")),
            "surprise": finite_float(candidate.get("surprise")),
        }
        attributions = _normalize_attributions(candidate.get("attributions"))
        if attributions:
            entry["attributions"] = attributions
        results.append(entry)
    return results


def _input_values(value: dict[Any, Any]) -> dict[str, float | None]:
    return {
        name[:120]: finite_float(number)
        for name, number in list(value.items())[:MAX_STORED_INPUTS]
        if isinstance(name, str)
    }


def _normalize_detector_inputs(value: Any) -> list[dict[str, Any]]:
    """The features each detector scored, as it received them, bounded and JSON-safe.

    One detector reports ``{feature: value}``; combined detectors report
    ``{detector_id: {feature: value}}``. Both become a list of
    ``{"detector_id", "inputs"}``, with no detector id for a single detector.
    """
    if not isinstance(value, dict) or not value:
        return []
    if all(isinstance(inputs, dict) for inputs in value.values()):
        return [
            {"detector_id": identifier[:100], "inputs": _input_values(inputs)}
            for identifier, inputs in list(value.items())[:MAX_DETECTORS]
            if isinstance(identifier, str)
        ]
    return [{"detector_id": None, "inputs": _input_values(value)}]


def _normalize_issued(value: Any) -> dict[str, Any] | None:
    """Validate and bound a forward forecast trajectory issued after an observation."""
    if not isinstance(value, dict):
        return None
    issued_at = value.get("issued_at")
    origin_step = _optional_nonnegative_int(value.get("origin_step"))
    time_basis = value.get("time_basis")
    raw_points = value.get("points")
    if (
        not isinstance(issued_at, str)
        or origin_step is None
        or time_basis not in {"estimated_cadence", "unavailable"}
        or not isinstance(raw_points, list)
    ):
        return None
    origin_time = value.get("origin_time")
    step_seconds = finite_float(value.get("step_seconds"))
    if step_seconds is not None and step_seconds <= 0:
        step_seconds = None
    points: list[dict[str, Any]] = []
    for item in raw_points[:64]:
        if not isinstance(item, dict):
            continue
        lead = _optional_nonnegative_int(item.get("lead"))
        target_step = _optional_nonnegative_int(item.get("target_step"))
        expected = finite_float(item.get("expected"))
        if lead is None or lead < 1 or target_step is None or expected is None:
            continue
        lower = finite_float(item.get("lower"))
        upper = finite_float(item.get("upper"))
        banded = lower is not None and upper is not None and lower <= upper
        target_time = item.get("target_time")
        points.append(
            {
                "lead": lead,
                "target_step": target_step,
                "target_time": target_time[:64]
                if isinstance(target_time, str)
                else None,
                "expected": expected,
                "lower": lower if banded else None,
                "upper": upper if banded else None,
            }
        )
    if not points:
        return None
    return {
        "issued_at": issued_at[:64],
        "origin_step": origin_step,
        "origin_time": origin_time[:64] if isinstance(origin_time, str) else None,
        "time_basis": time_basis,
        "step_seconds": step_seconds,
        "points": points,
    }


def _normalize_forecasts(value: Any) -> list[dict[str, Any]]:
    """What each forecaster step expected of the observation, bounded and JSON-safe.

    An entry needs its step, the feature it scores and the expected value. The
    band is kept only whole: a step without a boundary in its own score units
    reports none.
    """
    if not isinstance(value, list):
        return []
    forecasts = []
    for candidate in value[:MAX_DETECTORS]:
        if not isinstance(candidate, dict):
            continue
        identifier, target = candidate.get("detector_id"), candidate.get("target")
        expected = finite_float(candidate.get("expected"))
        if (
            not isinstance(identifier, str)
            or not isinstance(target, str)
            or expected is None
        ):
            continue
        lower = finite_float(candidate.get("lower"))
        upper = finite_float(candidate.get("upper"))
        banded = lower is not None and upper is not None and lower <= upper
        slot = candidate.get("slot")
        entry: dict[str, Any] = {
            "detector_id": identifier[:100],
            "target": target[:120],
            "slot": slot[:120] if isinstance(slot, str) else None,
            "lead": _optional_nonnegative_int(candidate.get("lead")),
            "expected": expected,
            "lower": lower if banded else None,
            "upper": upper if banded else None,
        }
        issued = _normalize_issued(candidate.get("issued"))
        if issued is not None:
            entry["issued"] = issued
        forecasts.append(entry)
    return forecasts


def _normalize_tracker_results(value: Any) -> list[dict[str, Any]]:
    """Return a bounded, JSON-safe projection of runtime tracker evidence."""
    if not isinstance(value, list):
        return []

    normalized_results: list[dict[str, Any]] = []
    for candidate in value[:16]:
        if not isinstance(candidate, dict):
            continue
        tracker_id = candidate.get("tracker_id")
        betting_function = candidate.get("betting_function")
        alarm_statistic = candidate.get("alarm_statistic")
        threshold = finite_float(candidate.get("threshold"))
        if (
            not all(
                isinstance(item, str)
                for item in (tracker_id, betting_function, alarm_statistic)
            )
            or threshold is None
        ):
            continue

        raw_statistics = candidate.get("statistics")
        statistics: dict[str, dict[str, Any]] = {}
        if isinstance(raw_statistics, dict):
            for name in (
                "martingale",
                "restarted_martingale",
                "cusum",
                "shiryaev_roberts",
            ):
                statistic = raw_statistics.get(name)
                if not isinstance(statistic, dict):
                    continue
                statistics[name] = {
                    "value": finite_float(statistic.get("value")),
                    "is_infinite": bool(statistic.get("is_infinite", False)),
                    "log_value": finite_float(statistic.get("log_value")),
                }

        parameters = candidate.get("betting_parameters")
        normalized_results.append(
            {
                "tracker_id": tracker_id,
                "betting_function": betting_function,
                "betting_parameters": parameters
                if isinstance(parameters, dict)
                else {},
                "alarm_statistic": alarm_statistic,
                "statistic_value": finite_float(candidate.get("statistic_value")),
                "statistic_is_infinite": bool(
                    candidate.get("statistic_is_infinite", False)
                ),
                "log_statistic_value": finite_float(
                    candidate.get("log_statistic_value")
                ),
                "statistics": statistics,
                "e_value": finite_float(candidate.get("e_value")),
                "e_value_is_infinite": bool(
                    candidate.get("e_value_is_infinite", False)
                ),
                "log_e_value": finite_float(candidate.get("log_e_value")),
                "threshold": threshold,
                "threshold_horizon": _optional_nonnegative_int(
                    candidate.get("threshold_horizon")
                ),
                "threshold_window_position": _optional_nonnegative_int(
                    candidate.get("threshold_window_position")
                ),
                "threshold_window_reset": bool(
                    candidate.get("threshold_window_reset", False)
                ),
                "alarm_fired": bool(candidate.get("alarm_fired", False)),
                # Each tracker keeps its own flag: the row's muted says only
                # that some tracker's crossing was held back.
                "alarm_muted": bool(candidate.get("alarm_muted", False)),
                "alarm_active": bool(candidate.get("alarm_active", False)),
                "alarm_count": _nonnegative_int(candidate.get("alarm_count")),
                "tested_count": _nonnegative_int(candidate.get("tested_count")),
            }
        )
    return normalized_results


@dataclass(frozen=True)
class PreparedResult:
    result: AnomalyResult
    anomalies: list[dict[str, Any]]
    evidence: list[dict[str, Any]]


class ResultProjector:
    def __init__(self, service_id: str):
        # Rows are scoped to one monitor.
        self.service_id = service_id

    def prepare(self, result: AnomalyResult) -> PreparedResult:
        if result.should_persist and not result.readings:
            raise ValueError("A stored result must name the readings it came from")
        anomalies = self._build_records([result] if result.is_anomaly else [])
        evidence = self._build_evidence_records([result])
        if is_inference(result.context) and not evidence and not anomalies:
            raise ValueError("Operational result is missing valid evidence references")
        return PreparedResult(result, anomalies, evidence)

    @staticmethod
    def _derive_anomaly_type(result: AnomalyResult) -> str:
        """Map detector output to stored anomaly semantics."""
        alignment_context = (result.context or {}).get("alignment", {})
        strategy = _strategy(result)
        if strategy == "component_graph":
            return "component_graph"
        if strategy == "static_conformal":
            if bool(alignment_context.get("aligned_vector")):
                return "ml_conformal_static_multivariate"
            return "ml_conformal_static_univariate"
        if bool(alignment_context.get("aligned_vector")):
            return "ml_adaptive_stream_multivariate"
        return "ml_adaptive_stream_univariate"

    @staticmethod
    def _derive_anomaly_value(result: AnomalyResult) -> float:
        """Persist the p-value used by the active detector when available."""
        static_context = (result.context or {}).get("static_conformal", {})
        conformal_pvalue = static_context.get("p_value")
        if isinstance(conformal_pvalue, int | float):
            conformal_pvalue = float(conformal_pvalue)
            if math.isfinite(conformal_pvalue):
                return conformal_pvalue
        return float(result.anomaly_score)

    def _build_records(
        self,
        results: list[AnomalyResult],
    ) -> list[dict[str, Any]]:
        return [
            {
                "timestamp": result.timestamp,
                "service_id": self.service_id or "",
                "reading_ids": list(result.readings),
                "anomaly_type": self._derive_anomaly_type(result),
                "anomaly_value": self._derive_anomaly_value(result),
                "value_type": VALUE_TYPES[_strategy(result)],
            }
            for result in results
        ]

    def _build_evidence_records(
        self, results: list[AnomalyResult]
    ) -> list[dict[str, Any]]:
        service_id = self.service_id
        if not service_id:
            return []

        records = []
        for result in results:
            context_key = inference_key(result.context)
            if context_key is None:
                continue
            context = (result.context or {})[context_key]
            is_static = context_key == "static_conformal"
            is_adaptive = not is_static
            p_value = context.get("p_value")
            sequence_number = context.get(
                "tested_count", context.get("sequence_number")
            )
            threshold = context.get(
                "threshold", context.get("restarted_ville_threshold")
            )
            anomaly_score = context.get("anomaly_score", result.anomaly_score)
            if is_static and (
                not isinstance(p_value, int | float) or not math.isfinite(p_value)
            ):
                continue
            if is_adaptive and (
                not isinstance(anomaly_score, int | float)
                or not math.isfinite(anomaly_score)
            ):
                continue
            if not isinstance(sequence_number, int) or sequence_number < 1:
                continue
            if not isinstance(threshold, int | float) or not math.isfinite(threshold):
                continue

            canonical_timestamp = max(result.readings.values())

            records.append(
                {
                    "service_id": service_id,
                    "timestamp": canonical_timestamp,
                    "sequence_number": sequence_number,
                    "reading_ids": list(result.readings),
                    "input_timestamps": {
                        reading_id: timestamp.isoformat()
                        for reading_id, timestamp in result.readings.items()
                    },
                    "strategy": (
                        "static_baseline"
                        if is_static
                        else (
                            "component_graph"
                            if context_key == "component_graph"
                            else "adaptive_stream"
                        )
                    ),
                    "model_type": (
                        (result.context or {}).get("model_type")
                        or result.model_info.get("model_type")
                    ),
                    "p_value": float(p_value) if is_static else None,
                    "anomaly_score": (float(anomaly_score) if is_adaptive else None),
                    "e_value": finite_float(context.get("e_value")),
                    "e_value_is_infinite": bool(
                        context.get("e_value_is_infinite", False)
                    ),
                    "log_e_value": finite_float(context.get("log_e_value")),
                    "restarted_martingale": finite_float(
                        context.get("restarted_martingale")
                    ),
                    "restarted_martingale_is_infinite": bool(
                        context.get("restarted_martingale_is_infinite", False)
                    ),
                    "log_restarted_martingale": finite_float(
                        context.get("log_restarted_martingale")
                    ),
                    "tracker_results": _normalize_tracker_results(
                        context.get("tracker_results")
                    ),
                    "detector_results": _normalize_detector_results(
                        context.get("detectors")
                    ),
                    "detector_inputs": _normalize_detector_inputs(
                        result.processed_features
                    ),
                    "forecasts": _normalize_forecasts(context.get("forecasts")),
                    "threshold": float(threshold),
                    "alarm": bool(context.get("alarm_fired", False)),
                    "muted": bool(context.get("alarm_muted", False)),
                }
            )
        return records
