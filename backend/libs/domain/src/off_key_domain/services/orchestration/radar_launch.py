"""Build the typed launch and the labels of a RADAR monitor workload."""

from datetime import UTC, datetime

from off_key_core.config.logs import logger
from off_key_core.models import ADAPTIVE_MODEL_FAMILY, STATIC_MODEL_FAMILY
from off_key_core.models.pipelines import derive_monitoring_config
from off_key_core.schemas.radar import RadarStartConfig
from off_key_core.schemas.radar_launch import MonitorLaunch

from ...config.config import get_radar_runtime_settings, get_tactic_settings
from ...config.system_live import get_system_live_settings
from ...models.catalog import validate_model_params


def build_monitor_launch(
    *,
    service_id: str,
    lifecycle_version: int,
    collection_fingerprint: str,
    config: RadarStartConfig,
    validate_params: bool,
) -> MonitorLaunch:
    """The launch of one monitor generation.

    ``validate_params`` checks the model parameters, with catalogue defaults
    filled in, against the detector catalogue. A persisted launch was validated
    when it was saved, so rebuilding it skips the check.
    """
    if config.component_graph is None and validate_params:
        monitoring = config.monitoring
        try:
            validate_model_params(
                monitoring.model_type,
                monitoring.model_params,
                family=(
                    ADAPTIVE_MODEL_FAMILY
                    if monitoring.strategy == "adaptive_stream"
                    else STATIC_MODEL_FAMILY
                ),
            )
        except ValueError as exc:
            logger.error(
                "Invalid model parameters for %s: %s", monitoring.model_type, exc
            )
            raise ValueError(f"Invalid model parameters: {exc}") from exc
    return MonitorLaunch(
        service_id=service_id,
        lifecycle_version=lifecycle_version,
        collection_fingerprint=collection_fingerprint,
        pipeline=config.pipeline,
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
    if launch.component_graph is not None:
        strategy = "component_graph"
        model_type = "component_graph"
    else:
        assert launch.pipeline is not None
        monitoring = derive_monitoring_config(launch.pipeline.definition)
        strategy = monitoring.strategy
        model_type = monitoring.model_type
    return {
        "owner": "tactic_middleware",
        "started_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "purpose": "RADAR anomaly detection service",
        "env": get_radar_runtime_settings().ENVIRONMENT,
        "service_type": "radar",
        "managed_by": "tactic",
        "monitoring_strategy": strategy,
        "radar_model_type": model_type,
        "radar_config_fingerprint": launch.fingerprint(),
        "radar_image": radar_image,
        "radar_service_id": launch.service_id,
        "radar_lifecycle_version": str(launch.lifecycle_version),
    }
