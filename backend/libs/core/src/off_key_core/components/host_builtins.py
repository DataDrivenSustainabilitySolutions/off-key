"""Canonical specifications for host-backed remote model components.

Host-backed components share the exact `Card`, typed ports, and `sha256:`
pinning contract as WebAssembly components, while executing inference via the
parent process's sidecar client (`FORECAST_API_URL`, and later general GPU
inference providers) over `aberration-host`'s stdio host-call channel.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..utils.forecast_client import (
    ForecastClient,
    ForecastServiceError,
    InferenceRouter,
)

TIMESTRAL_NAME = "timestral-forecaster"
TIMESTRAL_VERSION = "0.1.0"

TIMESTRAL_MODELS: tuple[str, ...] = (
    "mistralai/Timestral-5M",
    "mistralai/Timestral-28M",
    "mistralai/Timestral-123M",
    "mistralai/Timestral-209M",
    "seasonal-naive",
)

WINDOW_SCORER_NAME = "window-scorer"
WINDOW_SCORER_VERSION = "0.1.0"

WINDOW_SCORER_MODELS: tuple[str, ...] = (
    "multivariate/pca-reconstruction",
    "multivariate/mahalanobis-distance",
)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _card_digest(card: Mapping[str, Any]) -> str:
    return f"sha256:{hashlib.sha256(_canonical_json(card).encode('utf-8')).hexdigest()}"


@dataclass(frozen=True)
class HostBuiltinSpec:
    """One host-backed component built into `aberration-host`."""

    name: str
    version: str
    runtime: str
    card: dict[str, Any]
    digest: str

    @property
    def component(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def default_model(self) -> str | None:
        settings = self.card.get("settings")
        if not isinstance(settings, list):
            return None
        for item in settings:
            if not isinstance(item, Mapping) or item.get("name") != "model":
                continue
            kind = item.get("kind")
            if isinstance(kind, Mapping):
                choice = kind.get("choice")
                if isinstance(choice, Mapping) and isinstance(
                    choice.get("default"), str
                ):
                    return choice["default"]
        return None


_TIMESTRAL_CARD: dict[str, Any] = {
    "title": "Timestral forecaster",
    "description": (
        "Pretrained quantile forecaster served by the forecast sidecar. "
        "Caches multi-step forecasts on a stride to keep CPU usage bounded "
        "and scores how far each reading misses the forecast band."
    ),
    "role": "model",
    "category": "pretrained-forecaster",
    "version": TIMESTRAL_VERSION,
    "inputs": [
        {
            "name": "x",
            "description": "Reading or feature series to forecast and score.",
            "type": "features",
            "shape": "per-feature",
        }
    ],
    "outputs": [
        {
            "name": "score",
            "description": (
                "Distance from the forecast median in half-band widths "
                "(0 at median, 1 at interval edge, >1 outside)."
            ),
            "type": "score",
            "shape": "per-feature",
        },
        {
            "name": "residual",
            "description": (
                "Signed forecast error (observed minus forecast median) for "
                "downstream calibration, smoothing, or rules."
            ),
            "type": "features",
            "shape": "per-feature",
        },
        {
            "name": "expected",
            "description": "Forecast median value for each input feature.",
            "type": "features",
            "shape": "per-feature",
        },
    ],
    "settings": [
        {
            "name": "model",
            "description": (
                "Pretrained checkpoint or baseline served by the forecast service."
            ),
            "kind": {
                "choice": {
                    "options": list(TIMESTRAL_MODELS),
                    "default": TIMESTRAL_MODELS[0],
                }
            },
        },
        {
            "name": "context",
            "description": "Number of recent readings kept as forecast context.",
            "kind": {"integer": {"min": 16, "max": 2048, "default": 128}},
        },
        {
            "name": "horizon",
            "description": "Future steps forecasted per call and cached across ticks.",
            "kind": {"integer": {"min": 1, "max": 128, "default": 16}},
        },
        {
            "name": "stride",
            "description": "Ticks between forecast refreshes (capped at horizon).",
            "kind": {"integer": {"min": 1, "max": 128, "default": 16}},
        },
        {
            "name": "interval",
            "description": (
                "Quantile band used to normalize scores and draw forecast bounds."
            ),
            "kind": {
                "choice": {
                    "options": ["80%", "90%", "98%"],
                    "default": "90%",
                }
            },
        },
    ],
    "learns": False,
}

_WINDOW_SCORER_CARD: dict[str, Any] = {
    "title": "Multivariate window scorer",
    "description": (
        "Host-backed multivariate anomaly scorer operating on sliding "
        "[context, features] windows via the model inference service. "
        "Captures cross-sensor correlation breaks on CPU today and GPU "
        "transformer models as providers are added."
    ),
    "role": "model",
    "category": "window-scorer",
    "version": WINDOW_SCORER_VERSION,
    "inputs": [
        {
            "name": "x",
            "description": (
                "Multivariate reading or feature vector scored as a sliding window."
            ),
            "type": "features",
            "shape": "joint",
        }
    ],
    "outputs": [
        {
            "name": "score",
            "description": (
                "Multivariate anomaly score for the latest tick in the sliding window."
            ),
            "type": "score",
            "shape": "joint",
        }
    ],
    "settings": [
        {
            "name": "model",
            "description": (
                "Multivariate window scoring model served by the inference service."
            ),
            "kind": {
                "choice": {
                    "options": list(WINDOW_SCORER_MODELS),
                    "default": WINDOW_SCORER_MODELS[0],
                }
            },
        },
        {
            "name": "context",
            "description": (
                "Number of recent multivariate ticks kept in each scoring window."
            ),
            "kind": {"integer": {"min": 16, "max": 2048, "default": 64}},
        },
        {
            "name": "stride",
            "description": (
                "Ticks between remote scoring calls (holds latest score in between)."
            ),
            "kind": {"integer": {"min": 1, "max": 64, "default": 1}},
        },
    ],
    "learns": False,
}

HOST_BUILTINS: dict[str, HostBuiltinSpec] = {
    TIMESTRAL_NAME: HostBuiltinSpec(
        name=TIMESTRAL_NAME,
        version=TIMESTRAL_VERSION,
        runtime="remote-forecast",
        card=_TIMESTRAL_CARD,
        digest=_card_digest(_TIMESTRAL_CARD),
    ),
    WINDOW_SCORER_NAME: HostBuiltinSpec(
        name=WINDOW_SCORER_NAME,
        version=WINDOW_SCORER_VERSION,
        runtime="remote-inference",
        card=_WINDOW_SCORER_CARD,
        digest=_card_digest(_WINDOW_SCORER_CARD),
    ),
}


def lookup_host_builtin(name: str) -> HostBuiltinSpec | None:
    """Return the host-backed built-in specification for ``name``, if any."""
    return HOST_BUILTINS.get(name)


def is_host_builtin(name: str, digest: str | None = None) -> bool:
    """Whether ``name`` (and optional pinned ``digest``) matches a host built-in."""
    spec = HOST_BUILTINS.get(name)
    if spec is None:
        return False
    return digest is None or spec.digest == digest


def graph_remote_models(graph: Mapping[str, Any]) -> list[str]:
    """Return unique model IDs referenced by any remote host-backed model nodes."""
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return []
    models: list[str] = []
    seen: set[str] = set()
    for node in nodes:
        if not isinstance(node, Mapping):
            continue
        spec_str = node.get("component")
        if not isinstance(spec_str, str) or "@" not in spec_str:
            continue
        name = spec_str.split("@", 1)[0]
        builtin = HOST_BUILTINS.get(name)
        if builtin is None or not builtin.runtime.startswith("remote-"):
            continue
        settings = node.get("settings")
        model = (
            settings.get("model")
            if isinstance(settings, Mapping) and isinstance(settings.get("model"), str)
            else builtin.default_model
        )
        if model and model not in seen:
            seen.add(model)
            models.append(model)
    return models


def graph_uses_remote_models(graph: Mapping[str, Any]) -> bool:
    """Whether any node in ``graph`` references a remote host-backed built-in."""
    return bool(graph_remote_models(graph))


def graph_remote_forecast_models(graph: Mapping[str, Any]) -> list[str]:
    """Return unique forecast model IDs referenced by remote-forecast nodes."""
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return []
    models: list[str] = []
    seen: set[str] = set()
    for node in nodes:
        if not isinstance(node, Mapping):
            continue
        spec_str = node.get("component")
        if not isinstance(spec_str, str) or "@" not in spec_str:
            continue
        name = spec_str.split("@", 1)[0]
        builtin = HOST_BUILTINS.get(name)
        if builtin is None or builtin.runtime != "remote-forecast":
            continue
        settings = node.get("settings")
        model = (
            settings.get("model")
            if isinstance(settings, Mapping) and isinstance(settings.get("model"), str)
            else TIMESTRAL_MODELS[0]
        )
        if model not in seen:
            seen.add(model)
            models.append(model)
    return models


def graph_uses_remote_forecast(graph: Mapping[str, Any]) -> bool:
    """Whether any node in ``graph`` references a remote-forecast host built-in."""
    return bool(graph_remote_forecast_models(graph))


def _handle_forecast_call(
    message: Mapping[str, Any],
    client: ForecastClient | InferenceRouter,
    *,
    retryable_unavailable: bool,
) -> dict[str, Any]:
    model = message.get("model")
    horizon = message.get("horizon")
    series = message.get("series")
    if (
        not isinstance(model, str)
        or not isinstance(horizon, int)
        or not isinstance(series, list)
    ):
        return {
            "ok": False,
            "error": "Malformed forecast host call payload",
            "retryable": False,
        }
    try:
        response = client.forecast(model, series, horizon)
    except ForecastServiceError as exc:
        retryable = retryable_unavailable and (exc.status is None or exc.status >= 500)
        return {"ok": False, "error": str(exc), "retryable": retryable}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "retryable": False}
    return {
        "ok": True,
        "levels": list(response.levels),
        "quantiles": response.quantiles,
    }


def _handle_infer_call(
    message: Mapping[str, Any],
    client: ForecastClient | InferenceRouter,
    *,
    retryable_unavailable: bool,
) -> dict[str, Any]:
    task = message.get("task")
    if task != "score_window":
        return {
            "ok": False,
            "error": f"Unsupported inference task: {task!r}",
            "retryable": False,
        }
    model = message.get("model")
    windows = message.get("windows")
    if not isinstance(model, str) or not isinstance(windows, list):
        return {
            "ok": False,
            "error": "Malformed infer host call payload",
            "retryable": False,
        }
    try:
        scored = client.score_window(model, windows)
    except ForecastServiceError as exc:
        retryable = retryable_unavailable and (exc.status is None or exc.status >= 500)
        return {"ok": False, "error": str(exc), "retryable": retryable}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "retryable": False}
    reply: dict[str, Any] = {"ok": True, "scores": scored.scores}
    if scored.feature_scores is not None:
        reply["feature_scores"] = scored.feature_scores
    return reply


def handle_host_call(
    message: Mapping[str, Any],
    forecast_client: ForecastClient | InferenceRouter | None,
    *,
    retryable_unavailable: bool = False,
) -> dict[str, Any]:
    """Execute one stdio JSON-RPC call emitted by ``aberration-host``.

    ``retryable_unavailable`` should be ``True`` for live RADAR monitors (so a
    monitor keeps running while weights download or during transient network
    blips) and ``False`` for offline replays (so the user receives an immediate
    actionable error).
    """
    call = message.get("call")
    if call not in {"forecast", "infer"}:
        return {
            "ok": False,
            "error": f"Unsupported host call: {call!r}",
            "retryable": False,
        }
    if forecast_client is None:
        return {
            "ok": False,
            "error": (
                "This graph uses a host-backed model, but the model inference service "
                "(FORECAST_API_URL / GPU_INFERENCE_API_URL) is not configured."
            ),
            "retryable": False,
        }
    if call == "forecast":
        return _handle_forecast_call(
            message, forecast_client, retryable_unavailable=retryable_unavailable
        )
    return _handle_infer_call(
        message, forecast_client, retryable_unavailable=retryable_unavailable
    )
