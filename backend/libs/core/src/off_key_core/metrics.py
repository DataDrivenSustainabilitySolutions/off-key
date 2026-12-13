"""Prometheus metrics on a private port, for the scraper in the observability stack.

A process serves ``/metrics`` only when its entry point calls :func:`serve_metrics`
and ``METRICS_PORT`` names a port. No proxy routes that port, so metrics stay on
the stack's internal network. RADAR monitor children inherit the variable from
the pool but never call it, so they never bind the port.
"""

from prometheus_client import REGISTRY, start_http_server
from prometheus_client.registry import Collector
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from off_key_core.config.logs import logger


class MetricsSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore", frozen=True)

    # Unset or blank turns metrics off.
    METRICS_PORT: int | None = None

    @field_validator("METRICS_PORT", mode="before")
    @classmethod
    def blank_is_off(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("METRICS_PORT")
    @classmethod
    def unprivileged_port(cls, value: int | None) -> int | None:
        if value is not None and not 1024 <= value <= 65535:
            raise ValueError("METRICS_PORT must be between 1024 and 65535")
        return value


def serve_metrics(service: str, *collectors: Collector) -> int | None:
    """Register ``collectors`` and serve ``/metrics``; returns the port, if any."""
    port = MetricsSettings().METRICS_PORT
    if port is None:
        return None
    for collector in collectors:
        REGISTRY.register(collector)
    start_http_server(port, addr="0.0.0.0")
    logger.info("event=metrics.serving service=%s port=%d", service, port)
    return port
