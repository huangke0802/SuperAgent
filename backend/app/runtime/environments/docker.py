from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

from ..contracts import (
    EnvironmentCapabilities,
    LaunchSpec,
    ProcessHandle,
    SelfCheck,
)
from ..errors import PluginUnavailable, RuntimeValidationError
from .base import EnvironmentPlugin, StreamPump, validate_workspace

logger = logging.getLogger(__name__)


async def _docker(*args: str) -> tuple[int, str, str]:
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise PluginUnavailable(f"docker executable unavailable: {type(exc).__name__}") from exc
    stdout, stderr = await process.communicate()
    return (
        process.returncode or 0,
        stdout.decode("utf-8", "replace").strip(),
        stderr.decode("utf-8", "replace").strip(),
    )


def _gone(reason: str) -> bool:
    lowered = reason.lower()
    return (
        "no such container" in lowered
        or "no such object" in lowered
        or "not found" in lowered
    )


class DockerPlugin(EnvironmentPlugin):
    @property
    def name(self) -> str:
        return "docker"

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities(
            name="docker",
            requires_external_service=True,
            isolation="container:not-hardened",
            supports_session_resume=False,
            supports_process_group=False,
            supported_operations=("start", "stream", "stop", "cleanup", "wait"),
        )

    def self_check(self) -> SelfCheck:
        return SelfCheck(
            name="docker",
            registered=True,
            available=False,
            config_valid=True,
            external_dependency="docker-engine",
            detail="use async_self_check for Docker engine and image inspection",
        )

    async def async_self_check(self) -> SelfCheck:
        try:
            code, output, _ = await _docker("version", "--format", "{{.Server.Version}}")
        except PluginUnavailable as exc:
            return SelfCheck(
                name="docker",
                registered=True,
                available=False,
                config_valid=True,
                external_dependency="docker-engine",
                detail=str(exc),
            )
        if code != 0:
            return SelfCheck(
                name="docker",
                registered=True,
                available=False,
                config_valid=True,
                external_dependency="docker-engine",
                detail="docker engine is not reachable",
            )
        image_code, _, _ = await _docker("image", "inspect", self.config.docker_image)
        return SelfCheck(
            name="docker",
            registered=True,
            available=image_code == 0,
            config_valid=self.config.docker_network.lower() != "host",
            external_dependency=f"docker-engine:{output or 'unknown'}",
            detail=(
                f"image {self.config.docker_image} present; container is not a hardened boundary"
                if image_code == 0
                else f"image {self.config.docker_image} missing; build it before running"
            ),
        )

    def validate_workspace(self, path: Path) -> Path:
        return validate_workspace(path, self.config.workspace_root)

    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle:
        if self.config.docker_network.lower() == "host":
            raise RuntimeValidationError("host network is not allowed")
        workspace = self.validate_workspace(spec.workspace)
        tempdir = Path(tempfile.mkdtemp(prefix="superagent-docker-"))
        cidfile = tempdir / "cid"
        network = self.config.docker_network or "none"
        command = [
            "run",
            "--rm",
            "-i",
            f"--cidfile={cidfile}",
            f"--network={network}",
            "--user=10001:10001",
            f"--memory={self.config.docker_memory}",
            f"--cpus={self.config.docker_cpus}",
            f"--pids-limit={self.config.docker_pids_limit}",
            f"--volume={workspace}:/workspace:rw",
            "--workdir=/workspace",
        ]
        if spec.env:
            # Pass values through a host-side file, never as --env=KEY=VALUE
            # arguments where API keys would be visible in the process list.
            env_file = tempdir / "env"
            lines = [
                f"{key}={value}".replace("\r", "").replace("\n", " ")
                for key, value in spec.env.items()
            ]
            env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            env_file.chmod(0o600)
            command.append(f"--env-file={env_file}")
        image = (
            self.config.cli_image
            if spec.cli_id in {"claude", "kimi", "zcode", "qwen", "qoder"}
            else self.config.docker_image
        )
        command.extend([image, spec.program, *spec.args])

        try:
            process = await asyncio.create_subprocess_exec(
                "docker",
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            shutil.rmtree(tempdir, ignore_errors=True)
            raise PluginUnavailable("docker executable unavailable") from exc

        if process.stdin is not None:
            try:
                process.stdin.write(spec.stdin.encode("utf-8"))
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                process.stdin.close()

        container_id = await self._read_cid(cidfile, process)
        if not container_id:
            await self.stop(
                ProcessHandle(resource_id="docker:start-failed", raw=process, metadata={"tempdir": str(tempdir)}),
                0.0,
                0.0,
            )
            shutil.rmtree(tempdir, ignore_errors=True)
            raise PluginUnavailable("docker did not report a container id")

        pump = StreamPump(process.stdout, process.stderr)
        pump.start()
        return ProcessHandle(
            resource_id=f"container:{container_id[:12]}",
            raw=process,
            stdout=process.stdout,
            stderr=process.stderr,
            stdin=process.stdin,
            metadata={
                "container_id": container_id,
                "tempdir": str(tempdir),
                "pump": pump,
                "cli_id": spec.cli_id,
            },
        )

    @staticmethod
    async def _read_cid(cidfile: Path, process: asyncio.subprocess.Process) -> str | None:
        for _ in range(50):
            if cidfile.is_file():
                value = cidfile.read_text(encoding="utf-8").strip()
                if value:
                    return value
            if process.returncode is not None:
                break
            await asyncio.sleep(0.1)
        return None

    async def stream(self, handle: ProcessHandle) -> AsyncIterator[tuple[str, bytes]]:
        pump: StreamPump | None = handle.metadata.get("pump")
        if pump is None:
            return
        async for name, chunk in pump:
            yield name, chunk

    async def _container_state(self, container_id: str) -> tuple[str, str | None]:
        """Return running/stopped/unknown; inspect errors never count as stopped."""
        code, output, error = await _docker(
            "inspect", "--format", "{{.State.Running}}", container_id
        )
        if code == 0:
            return ("running" if output == "true" else "stopped"), None
        reason = error or output or f"docker inspect exited with {code}"
        if _gone(reason):
            return "stopped", None
        return "unknown", reason[:200]

    @staticmethod
    async def _wait_process(
        process: asyncio.subprocess.Process, timeout: float
    ) -> bool:
        if process.returncode is not None:
            return True
        try:
            await asyncio.wait_for(process.wait(), timeout=timeout)
            return True
        except TimeoutError:
            return False

    async def stop(
        self, handle: ProcessHandle, grace_seconds: float, force_grace_seconds: float
    ) -> bool:
        container_id = handle.metadata.get("container_id")
        process: asyncio.subprocess.Process = handle.raw
        if not container_id:
            return await self._wait_process(process, 0.2)
        state, _ = await self._container_state(str(container_id))
        if state == "unknown":
            return False
        if state == "stopped":
            return await self._wait_process(process, 1.0)

        await _docker("stop", f"--time={max(0, int(grace_seconds))}", str(container_id))
        if not await self._wait_process(process, grace_seconds + 1):
            state, _ = await self._container_state(str(container_id))
            if state == "unknown":
                return False
            if state == "running":
                await _docker("kill", str(container_id))
            if not await self._wait_process(process, force_grace_seconds + 1):
                return False
        state, _ = await self._container_state(str(container_id))
        return state == "stopped" and await self._wait_process(process, 0.2)

    async def cleanup(self, handle: ProcessHandle) -> bool:
        container_id = handle.metadata.get("container_id")
        pump: StreamPump | None = handle.metadata.get("pump")
        if pump is not None:
            await pump.close()
        process: asyncio.subprocess.Process = handle.raw

        if container_id:
            state, reason = await self._container_state(str(container_id))
            if state == "unknown":
                logger.warning("docker container state unknown: %s", reason)
                return False
            code, _, error = await _docker("rm", "-f", str(container_id))
            if code != 0 and not _gone(error) and not _gone(reason or ""):
                return False
            state, _ = await self._container_state(str(container_id))
            if state == "unknown":
                return False
        else:
            state = "stopped"

        if not await self._wait_process(process, 1.0):
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await self._wait_process(process, 0.5)

        tempdir = handle.metadata.get("tempdir")
        if tempdir:
            shutil.rmtree(str(tempdir), ignore_errors=True)
        return state == "stopped" and process.returncode is not None

    async def wait(self, handle: ProcessHandle) -> int | None:
        process: asyncio.subprocess.Process = handle.raw
        return await process.wait()
