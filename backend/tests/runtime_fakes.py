"""Test plugins for chat: controllable failures built on the real Local plugin."""

from __future__ import annotations

import asyncio

from app.runtime.contracts import LaunchSpec, ProcessHandle
from app.runtime.environments.local import LocalPlugin


class FailingPlugin(LocalPlugin):
    """`start` fails, so the CLI is never launched."""

    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle:
        raise OSError(f"simulated launch failure in {spec.workspace}")


class GatedPlugin(LocalPlugin):
    """The process starts, but no output is read until the gate opens."""

    def __init__(self, config) -> None:
        super().__init__(config)
        self.started = asyncio.Event()
        self.gate = asyncio.Event()

    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle:
        handle = await super().start(spec, run_id)
        handle.metadata["gate"] = self.gate
        self.started.set()
        return handle

    async def stream(self, handle: ProcessHandle):
        gate = handle.metadata.get("gate")
        if gate is not None:
            await gate.wait()
        async for item in super().stream(handle):
            yield item

    async def stop(self, handle, grace_seconds: float, force_grace_seconds: float) -> bool:
        self.gate.set()
        return await super().stop(handle, grace_seconds, force_grace_seconds)

    async def cleanup(self, handle: ProcessHandle) -> bool:
        self.gate.set()
        return await super().cleanup(handle)


class SlowStopPlugin(GatedPlugin):
    """Stopping takes a while, so "stopping" is a state that can be observed."""

    async def stop(self, handle, grace_seconds: float, force_grace_seconds: float) -> bool:
        await asyncio.sleep(0.6)
        return await super().stop(handle, grace_seconds, force_grace_seconds)


class UnconfirmedPlugin(GatedPlugin):
    """Stop and cleanup run, but cleanup is never confirmed."""

    async def stop(self, handle, grace_seconds: float, force_grace_seconds: float) -> bool:
        await super().stop(handle, grace_seconds, force_grace_seconds)
        return False

    async def cleanup(self, handle: ProcessHandle) -> bool:
        await super().cleanup(handle)
        return False
