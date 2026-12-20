"""The detector service that runs a monitor's design.

The conformal alarm policy runs a static baseline. Every other design, a
threshold on detectors of any kind or a calibration step that keeps adapting
a boundary, runs as an adaptive stream.
"""

from off_key_core.models.pipeline_calibration import calibrator_id

from .adaptive_detector import AdaptiveStreamDetectionService
from .component_detector import ComponentGraphDetectionService
from .detector import StaticConformalDetectionService


def detector_service_class(config):
    if config.component_graph is not None:
        return ComponentGraphDetectionService
    adapting = any(
        node.kind == "calibration" and calibrator_id(node.component) is not None
        for node in config.pipeline.definition.nodes
    )
    if not adapting and config.monitoring.strategy != "adaptive_stream":
        return StaticConformalDetectionService
    return AdaptiveStreamDetectionService
