from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class ComponentSettings(BaseSettings):
    """Where the server builds and replays components that agents write.

    Without a components directory and a writable build directory, the library
    still lists and reads components, and refuses to build them.
    """

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore", frozen=True)

    COMPONENT_LIBRARY_DIR: Path = Path("components/release")
    # The repository's `components/`: guest crate, WIT contract and lock file.
    COMPONENTS_DIR: Path | None = None
    # Kept between builds, so a change to a draft rebuilds in under a second.
    COMPONENT_BUILD_DIR: Path | None = None
    # The `aberration-host` binary that describes and replays a component.
    COMPONENT_HOST: Path | None = None
    COMPONENT_BUILD_SECONDS: float = 90.0
    COMPONENT_REPLAY_SECONDS: float = 30.0
    # The address space one build process may use.
    COMPONENT_BUILD_MEMORY_MB: int = 3072
    # The most recent ticks a replay reads, so one request cannot run for long.
    COMPONENT_REPLAY_TICKS: int = 200_000


@lru_cache(maxsize=1)
def get_component_settings() -> ComponentSettings:
    return ComponentSettings()
