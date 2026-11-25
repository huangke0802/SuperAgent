from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from pathlib import Path

from ..contracts import (
    EnvironmentCapabilities,
    LaunchSpec,
    ProcessHandle,
    SelfCheck,
)
from ..errors import PluginUnavailable
from .base import EnvironmentPlugin, StreamPump, validate_workspace


class LocalPlugin(EnvironmentPlugin):
    @property
    def name(self) -> str:
        return "local"

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities(
            name="local",
            requires_external_service=False,
            isolation="none",
            supports_session_resume=True,
            supports_process_group=os.name == "posix",
            supported_operations=("start", "stream", "stop", "cleanup", "wait"),
        )

    def self_check(self) -> SelfCheck:
        available = os.name == "posix"
        detail = (
            "local process group termination available; no isolation"
            if available
            else "controlled process-tree termination is not implemented on Windows"
        )
        return SelfCheck(
            name="local",
            registered=True,
            available=available,
            config_valid=True,
            external_dependency="none",
            detail=detail,
        )

    def validate_workspace(self, path: Path) -> Path:
        return validate_workspace(path, self.config.workspace_root)

    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle:
        env = {
            key: os.environ[key]
            for key in ("PATH", "LANG", "LC_ALL", "TMPDIR")
            if key in os.environ
        }
        env.update(spec.env)
        kwargs: dict[str, object] = {
            "cwd": spec.workspace,
            "env": env,
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "posix":
            kwargs["start_new_session"] = True
        try:
            process = await asyncio.create_subprocess_exec(
                spec.program, *spec.args, **kwargs
            )
        except (OSError, ValueError) as exc:
            raise PluginUnavailable(
                f"cannot start {spec.cli_id} in local environment: {type(exc).__name__}"
            ) from exc

        handle = ProcessHandle(
            resource_id=f"pid:{process.pid}",
            raw=process,
            stdout=process.stdout,
            stderr=process.stderr,
            stdin=process.stdin,
            metadata={
                "pgid": process.pid if os.name == "posix" else None,
                "pump": None,
                "cli_id": spec.cli_id,
            },
        )
        if process.stdin is not None:
            try:
                process.stdin.write(spec.stdin.encode("utf-8"))
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                process.stdin.close()

        pump = StreamPump(process.stdout, process.stderr)
        pump.start()
        handle.metadata["pump"] = pump
        return handle

    async def stream(self, handle: ProcessHandle) -> AsyncIterator[tuple[str, bytes]]:
        pump: StreamPump | None = handle.metadata.get("pump")
        if pump is None:
            return
        async for name, chunk in pump:
            yield name, chunk

    async def stop(
        self, handle: ProcessHandle, grace_seconds: float, force_grace_seconds: float
    ) -> bool:
        process: asyncio.subprocess.Process = handle.raw
        if process.returncode is not None:
            return True
        try:
            pgid = handle.metadata.get("pgid")
            if pgid is not None:
                os.killpg(int(pgid), signal.SIGTERM)
            else:
                process.terminate()
        except ProcessLookupError:
            return True
        except (OSError, AttributeError):
            return False

        try:
            await asyncio.wait_for(process.wait(), timeout=grace_seconds)
            return True
        except TimeoutError:
            pass
        try:
            pgid = handle.metadata.get("pgid")
            if pgid is not None:
                os.killpg(int(pgid), signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            return True
        except (OSError, AttributeError):
            return False
        try:
            await asyncio.wait_for(process.wait(), timeout=force_grace_seconds)
            return True
        except TimeoutError:
            return False

    async def cleanup(self, handle: ProcessHandle) -> bool:
        pump: StreamPump | None = handle.metadata.get("pump")
        if pump is not None:
            await pump.close()
        process: asyncio.subprocess.Process = handle.raw
        if process.returncode is None:
            await self.stop(handle, 0.0, 0.0)
        if handle.stdin is not None and not handle.stdin.is_closing():
            handle.stdin.close()
        return process.returncode is not None

    async def wait(self, handle: ProcessHandle) -> int | None:
        process: asyncio.subprocess.Process = handle.raw
        return await process.wait()
