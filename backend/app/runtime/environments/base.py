from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from pathlib import Path

from ..config import RuntimeConfig
from ..contracts import EnvironmentCapabilities, LaunchSpec, ProcessHandle, SelfCheck
from ..errors import RuntimeValidationError


def validate_workspace(path: Path, root: Path) -> Path:
    if not path.is_absolute():
        raise RuntimeValidationError("workspace path must be absolute")
    resolved_root = root.resolve()
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RuntimeValidationError("workspace path does not exist") from exc
    if not resolved.is_dir():
        raise RuntimeValidationError("workspace path is not a directory")
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise RuntimeValidationError("workspace path is outside the allowed root")
    return resolved


class StreamPump:
    """Concurrently drains two streams while preserving each stream's order."""

    def __init__(self, stdout: asyncio.StreamReader | None, stderr: asyncio.StreamReader | None) -> None:
        self._queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
        self._readers = [("stdout", stdout), ("stderr", stderr)]
        self._tasks: list[asyncio.Task[None]] = []
        self._pending = sum(1 for _, reader in self._readers if reader is not None)

    def start(self) -> None:
        for name, reader in self._readers:
            if reader is not None:
                self._tasks.append(asyncio.create_task(self._pump(name, reader)))

    async def _pump(self, name: str, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                await self._queue.put((name, chunk))
        finally:
            await self._queue.put((name, b""))

    def __aiter__(self) -> AsyncIterator[tuple[str, bytes]]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[tuple[str, bytes]]:
        while self._pending:
            name, chunk = await self._queue.get()
            if not chunk:
                self._pending -= 1
                continue
            yield name, chunk

    async def close(self) -> None:
        for task in self._tasks:
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


class EnvironmentPlugin(ABC):
    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def capabilities(self) -> EnvironmentCapabilities: ...

    def self_check(self) -> SelfCheck:
        return SelfCheck(
            name=self.name,
            registered=True,
            available=False,
            config_valid=True,
            external_dependency="unknown",
            detail="synchronous self-check is not implemented; use async_self_check",
        )

    @abstractmethod
    def validate_workspace(self, path: Path) -> Path: ...

    @abstractmethod
    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle: ...

    @abstractmethod
    async def stream(self, handle: ProcessHandle) -> AsyncIterator[tuple[str, bytes]]: ...

    @abstractmethod
    async def stop(
        self, handle: ProcessHandle, grace_seconds: float, force_grace_seconds: float
    ) -> bool: ...

    @abstractmethod
    async def cleanup(self, handle: ProcessHandle) -> bool: ...

    @abstractmethod
    async def wait(self, handle: ProcessHandle) -> int | None: ...
