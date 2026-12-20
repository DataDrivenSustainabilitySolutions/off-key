"""RADAR monitor entry point: run the monitor launch read from standard input.

The RADAR pool starts this module as a child process and writes the workload's
launch (``MonitorLaunch`` as JSON) to its standard input.
"""

import asyncio
import logging
import sys
from pathlib import Path

from off_key_core.config.bootstrap import start_service
from off_key_core.config.logs import bind_log_context, logger

from .config.config import get_radar_config, read_radar_launch
from .service import get_radar_service

LOGGER = "off_key_radar"


def use_launch_log_level(level: str) -> None:
    """Log at the level the launch names, whatever the pool's default is."""
    logging.getLogger(LOGGER).setLevel(level)


async def main():
    """Main entry point for RADAR service"""
    # The launch is validated after logging is configured, so a malformed one
    # is reported through the structured logger.
    start_service(
        "mqtt-radar",
        Path(__file__).parent / "config" / "logging.yaml",
        [("radar", lambda: read_radar_launch(sys.stdin))],
        context="RADAR service configuration",
    )
    cfg = get_radar_config()
    use_launch_log_level(cfg.log_level)
    # Every later line names its run, so one filter finds a run's whole log.
    bind_log_context(
        service_id=cfg.service_id,
        run_id=cfg.pipeline.run_id if cfg.pipeline is not None else None,
        revision_id=cfg.pipeline.revision_id if cfg.pipeline is not None else None,
    )
    logger.info("event=radar.service_bootstrap_start")
    logger.info(
        "event=radar.configuration_summary",
        extra={
            "topics": cfg.subscription_topics,
            "model_type": cfg.model_label,
            "db_write_enabled": cfg.db_write_enabled,
            "log_level": cfg.log_level,
        },
    )

    try:
        radar_service = get_radar_service()
        await radar_service.run()

    except KeyboardInterrupt:
        logger.info("event=radar.keyboard_interrupt")
    except Exception as e:
        logger.error("event=radar.fatal_error error=%s", str(e), exc_info=True)
        sys.exit(1)

    logger.info("event=radar.service_bootstrap_stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("event=radar.service_interrupted_by_user")
    except Exception as e:
        logger.error("event=radar.service_start_failed error=%s", str(e), exc_info=True)
        sys.exit(1)
