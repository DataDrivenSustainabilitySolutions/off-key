"""The detector service that runs a monitor's component graph."""

from .component_detector import ComponentGraphDetectionService


def detector_service_class(config):
    if config.component_graph is None:
        raise ValueError("RADAR requires a component_graph configuration")
    return ComponentGraphDetectionService
