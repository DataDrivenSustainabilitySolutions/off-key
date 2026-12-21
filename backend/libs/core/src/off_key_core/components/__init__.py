"""Shared host-backed component specifications and host-call RPC helpers."""

from .host_builtins import (
    HOST_BUILTINS,
    TIMESTRAL_MODELS,
    TIMESTRAL_NAME,
    TIMESTRAL_VERSION,
    WINDOW_SCORER_MODELS,
    WINDOW_SCORER_NAME,
    WINDOW_SCORER_VERSION,
    HostBuiltinSpec,
    graph_remote_forecast_models,
    graph_remote_models,
    graph_uses_remote_forecast,
    graph_uses_remote_models,
    handle_host_call,
    is_host_builtin,
    lookup_host_builtin,
)

__all__ = [
    "HOST_BUILTINS",
    "TIMESTRAL_MODELS",
    "TIMESTRAL_NAME",
    "TIMESTRAL_VERSION",
    "WINDOW_SCORER_MODELS",
    "WINDOW_SCORER_NAME",
    "WINDOW_SCORER_VERSION",
    "HostBuiltinSpec",
    "graph_remote_forecast_models",
    "graph_remote_models",
    "graph_uses_remote_forecast",
    "graph_uses_remote_models",
    "handle_host_call",
    "is_host_builtin",
    "lookup_host_builtin",
]
