from __future__ import annotations

from collections.abc import Mapping

from .adapters import ADAPTER_FACTORIES, AdapterFactory
from .config import RuntimeConfig
from .environments import ENVIRONMENT_FACTORIES, EnvironmentFactory
from .errors import CapabilityUnsupported
from .manager import RuntimeManager


def build_manager(
    config: RuntimeConfig,
    adapter_factories: Mapping[str, AdapterFactory] | None = None,
    environment_factories: Mapping[str, EnvironmentFactory] | None = None,
) -> RuntimeManager:
    adapters = dict(ADAPTER_FACTORIES if adapter_factories is None else adapter_factories)
    environments = dict(
        ENVIRONMENT_FACTORIES if environment_factories is None else environment_factories
    )
    if config.adapter_name not in adapters:
        raise CapabilityUnsupported(f"unknown CLI adapter: {config.adapter_name}")
    if config.environment_name not in environments:
        raise CapabilityUnsupported(
            f"unknown execution environment: {config.environment_name}"
        )
    return RuntimeManager(config, adapters, environments)


__all__ = ["build_manager"]
