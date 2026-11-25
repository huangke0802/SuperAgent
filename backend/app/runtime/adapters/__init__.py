from __future__ import annotations

from collections.abc import Callable

from ..config import RuntimeConfig
from .base import AgentAdapter
from .claude import ClaudeAdapter
from .mock import MockAdapter

AdapterFactory = Callable[[RuntimeConfig], AgentAdapter]

ADAPTER_FACTORIES: dict[str, AdapterFactory] = {
    "mock": MockAdapter,
    "claude": ClaudeAdapter,
}

__all__ = ["ADAPTER_FACTORIES", "AgentAdapter", "ClaudeAdapter", "MockAdapter"]
