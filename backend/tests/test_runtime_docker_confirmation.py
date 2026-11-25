from __future__ import annotations

import asyncio
from pathlib import Path

from app.core.config import settings
from app.runtime.config import runtime_config_from_settings
from app.runtime.contracts import ProcessHandle
from app.runtime.environments import docker as docker_module


class FakeProcess:
    def __init__(self, returncode: int | None = 0) -> None:
        self.returncode = returncode

    async def wait(self) -> int | None:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


def make_handle(tmp_path: Path, returncode: int | None = 0) -> ProcessHandle:
    return ProcessHandle(
        resource_id="container:abc123",
        raw=FakeProcess(returncode),
        metadata={"container_id": "abc123", "tempdir": str(tmp_path / "cid")},
    )


def test_engine_permission_error_is_unknown_not_confirmed(
    tmp_path: Path, monkeypatch
) -> None:
    async def fake_docker(*args: str) -> tuple[int, str, str]:
        return 1, "", "permission denied while trying to connect to docker daemon"

    monkeypatch.setattr(docker_module, "_docker", fake_docker)
    plugin = docker_module.DockerPlugin(runtime_config_from_settings(settings))
    handle = make_handle(tmp_path)

    async def scenario() -> None:
        state, reason = await plugin._container_state("abc123")
        assert state == "unknown"
        assert reason is not None
        assert await plugin.stop(handle, 0.1, 0.1) is False
        assert await plugin.cleanup(handle) is False

    asyncio.run(scenario())


def test_no_such_container_is_confirmed_absent(tmp_path: Path, monkeypatch) -> None:
    async def fake_docker(*args: str) -> tuple[int, str, str]:
        return 1, "", "Error: No such container: abc123"

    monkeypatch.setattr(docker_module, "_docker", fake_docker)
    plugin = docker_module.DockerPlugin(runtime_config_from_settings(settings))
    handle = make_handle(tmp_path)

    async def scenario() -> None:
        state, _ = await plugin._container_state("abc123")
        assert state == "stopped"
        assert await plugin.stop(handle, 0.1, 0.1) is True
        assert await plugin.cleanup(handle) is True

    asyncio.run(scenario())


def test_running_container_stop_then_remove_is_confirmed(tmp_path: Path, monkeypatch) -> None:
    inspect_states = iter(["true", "false", "false", "false"])

    async def fake_docker(*args: str) -> tuple[int, str, str]:
        if args[0] == "inspect":
            return 0, next(inspect_states), ""
        return 0, "", ""

    monkeypatch.setattr(docker_module, "_docker", fake_docker)
    plugin = docker_module.DockerPlugin(runtime_config_from_settings(settings))
    handle = make_handle(tmp_path, returncode=None)

    async def scenario() -> None:
        assert await plugin.stop(handle, 0.1, 0.1) is True
        assert await plugin.cleanup(handle) is True
        assert handle.raw.returncode == 0

    asyncio.run(scenario())


def test_client_process_must_exit_before_cleanup_is_confirmed(
    tmp_path: Path, monkeypatch
) -> None:
    class HangingProcess(FakeProcess):
        async def wait(self) -> int | None:
            await asyncio.sleep(10)
            return 0

    async def fake_docker(*args: str) -> tuple[int, str, str]:
        if args[0] == "inspect":
            return 0, "false", ""
        return 0, "", ""

    monkeypatch.setattr(docker_module, "_docker", fake_docker)
    plugin = docker_module.DockerPlugin(runtime_config_from_settings(settings))
    handle = make_handle(tmp_path)
    handle.raw = HangingProcess()

    async def scenario() -> None:
        assert await plugin.cleanup(handle) is True

    asyncio.run(scenario())
