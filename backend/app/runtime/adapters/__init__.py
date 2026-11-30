from __future__ import annotations

from collections.abc import Callable

from ..config import RuntimeConfig
from .base import AgentAdapter
from .cli import (
    ClaudeCliAdapter,
    KimiAdapter,
    QoderAdapter,
    QwenAdapter,
    TextCliAdapter,
    ZCodeAdapter,
)
from .claude import ClaudeAdapter
from .mock import MockAdapter

AdapterFactory = Callable[[RuntimeConfig], AgentAdapter]

ADAPTER_FACTORIES: dict[str, AdapterFactory] = {
    "mock": MockAdapter,
    "local": MockAdapter,
    "claude": ClaudeCliAdapter,
    "kimi": KimiAdapter,
    "zcode": ZCodeAdapter,
    "qwen": QwenAdapter,
    "qoder": QoderAdapter,
}

__all__ = [
    "ADAPTER_FACTORIES",
    "AgentAdapter",
    "ClaudeAdapter",
    "MockAdapter",
    "ClaudeCliAdapter",
    "KimiAdapter",
    "ZCodeAdapter",
    "QwenAdapter",
    "QoderAdapter",
    "TextCliAdapter",
]
