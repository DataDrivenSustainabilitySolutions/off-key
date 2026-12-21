"""Build the typed launch and the labels of a RADAR monitor workload."""

from datetime import UTC, datetime

from off_key_core.schemas.radar import RadarStartConfig
from off_key_core.schemas.radar_launch import MonitorLaunch

from ...config.config import get_radar_runtime_settings, get_tactic_settings
from ...config.system_live import get_system_live_settings


def build_monitor_launch(
    *,
    service_id: str,
    lifecycle_version: int,
    collection_fingerprint: str,
    config: RadarStartConfig,
    validate_params: bool = False,
) -> MonitorLaunch:
    """The launch of one component-graph monitor generation."""
    del validate_params
    return MonitorLaunch(
        service_id=service_id,
        lifecycle_version=lifecycle_version,
        collection_fingerprint=collection_fingerprint,
        component_graph=config.component_graph,
        performance=config.performance_config,
        limits=get_tactic_settings().config.radar_defaults,
        shadow=config.shadow,
        silence_after_seconds=config.silence_after_seconds,
        log_max_lateness_seconds=get_system_live_settings().INGEST_MAX_PAST_SECONDS,
        runtime_image=config.runtime_image,
        catalogue_revision=config.catalogue_revision,
        collection_revision=config.collection_revision,
    )


def build_radar_workload_labels(
    launch: MonitorLaunch, radar_image: str
) -> dict[str, str]:
    """The labels a monitor's workload row carries."""
    return {
        "owner": "tactic_middleware",
        "started_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "purpose": "RADAR anomaly detection service",
        "env": get_radar_runtime_settings().ENVIRONMENT,
        "service_type": "radar",
        "managed_by": "tactic",
        "monitoring_strategy": "component_graph",
        "radar_model_type": "component_graph",
        "radar_config_fingerprint": launch.fingerprint(),
        "radar_image": radar_image,
        "radar_service_id": launch.service_id,
        "radar_lifecycle_version": str(launch.lifecycle_version),
    }
