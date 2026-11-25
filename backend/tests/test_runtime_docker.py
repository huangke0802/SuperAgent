from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path

import pytest

from app.core.config import settings
from app.runtime.config import RuntimeConfig, runtime_config_from_settings
from app.runtime.contracts import EventType, FinalStatus, RunRequest
from app.runtime.environments.docker import _docker
from app.runtime.registry import build_manager

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_DOCKER_INTEGRATION") != "1",
    reason="set RUN_DOCKER_INTEGRATION=1 after building the runtime image",
)


def make_config(tmp_path: Path, **changes: object) -> RuntimeConfig:
    defaults: dict[str, object] = {
        "workspace_root": tmp_path,
        "environment_name": "docker",
        "docker_image": "superagent-runtime-mock:local",
        "timeout_seconds": 10.0,
        "stop_grace_seconds": 0.1,
        "force_grace_seconds": 0.1,
        "retention_seconds": 0.1,
        "reaper_interval_seconds": 0.1,
    }
    defaults.update(changes)
    config = replace(runtime_config_from_settings(settings), **defaults)  # type: ignore[arg-type]
    config.validate()
    return config


def request(config: RuntimeConfig, workspace: Path, **changes: object) -> RunRequest:
    values: dict[str, object] = {
        "goal": "分析会员提醒规则",
        "workspace": workspace,
        "adapter": "mock",
        "environment": "docker",
        "timeout_seconds": 5.0,
        "request_id": "docker-test-request",
    }
    values.update(changes)
    return RunRequest(**values)  # type: ignore[arg-type]


async def collect(handle) -> list:
    return [event async for event in handle.events()]


def workspace(config: RuntimeConfig, name: str = "ws") -> Path:
    path = config.workspace_root / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def test_docker_mock_success_and_temporary_container_cleanup(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        result = await handle.wait(timeout=10)
        events = await collect(handle)
        assert result.status == FinalStatus.SUCCEEDED
        assert result.resource_id is not None
        assert result.resource_id.startswith("container:")
        assert result.cleanup_confirmed is True
        assert any(
            event.type == EventType.OUTPUT and "会员提醒规则" in (event.text or "")
            for event in events
        )
        assert sum(1 for e in events if e.type == EventType.FINISHED) == 1
        container_id = result.resource_id.split(":", 1)[1]
        code, _, _ = await _docker("inspect", "--format", "{{.State.Running}}", container_id)
        assert code != 0
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_docker_nonzero_exit_is_failed(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="nonzero")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        result = await handle.wait(timeout=10)
        assert result.status == FinalStatus.FAILED
        assert result.error_category == "exit_code"
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_docker_cancel_stops_container(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="cancel")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config), timeout_seconds=5))
        async for event in handle.events():
            if event.type == EventType.OUTPUT:
                break
        assert await handle.cancel() is True
        result = await handle.wait(timeout=10)
        assert result.status == FinalStatus.CANCELLED
        assert result.cleanup_confirmed is True
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_docker_timeout_stops_container(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="timeout")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config), timeout_seconds=0.5))
        result = await handle.wait(timeout=10)
        assert result.status == FinalStatus.TIMED_OUT
        assert result.error_category == "timeout"
        assert result.cleanup_confirmed is True
        handle.release()
        await manager.close()

    asyncio.run(scenario())
