from __future__ import annotations

from collections.abc import Callable

from ..config import RuntimeConfig
from .base import EnvironmentPlugin
from .docker import DockerPlugin
from .local import LocalPlugin

EnvironmentFactory = Callable[[RuntimeConfig], EnvironmentPlugin]

ENVIRONMENT_FACTORIES: dict[str, EnvironmentFactory] = {
    "local": LocalPlugin,
    "docker": DockerPlugin,
}

__all__ = [
    "ENVIRONMENT_FACTORIES",
    "DockerPlugin",
    "EnvironmentPlugin",
    "LocalPlugin",
]
