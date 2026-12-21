"""Fail the RADAR image build when the runtime environment misses a RADAR import."""

import importlib
import pkgutil
import sys


def import_everything_radar_runs():
    import off_key_radar

    for module in pkgutil.walk_packages(
        off_key_radar.__path__, f"{off_key_radar.__name__}."
    ):
        if not module.name.endswith(".__main__"):
            importlib.import_module(module.name)


if __name__ == "__main__":
    try:
        import_everything_radar_runs()
    except ModuleNotFoundError as error:
        sys.exit(f"RADAR imports {error.name!r}, which its image does not contain.")
