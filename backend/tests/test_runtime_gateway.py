from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path

import pytest

from app.core.config import settings
from app.runtime.adapters.claude import ClaudeAdapter
from app.runtime.config import runtime_config_from_settings
from app.runtime.contracts import LaunchSpec, RunRequest
from app.runtime.environments import docker as docker_module
from app.runtime.errors import ConfigInvalid, PluginUnavailable
from app.runtime.manager import RuntimeManager
from app.runtime.registry import build_manager


def gateway_config(tmp_path: Path, **changes: object):
    base = replace(
        runtime_config_from_settings(settings),
        workspace_root=tmp_path,
        claude_base_url="http://model-gateway:4000",
        claude_auth_env_key="RUNTIME_GATEWAY_TOKEN",
        claude_default_model="deepseek-chat",
        model_aliases={"deepseek": "deepseek-chat", "glm": "glm-4.6"},
        allowed_model_ids=frozenset({"deepseek", "glm"}),
        **changes,
    )
    base.validate()
    return base


def test_claude_uses_gateway_env_and_model_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNTIME_GATEWAY_TOKEN", "runtime-virtual-key-not-provider-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-be-forwarded")
    config = gateway_config(tmp_path)
    adapter = ClaudeAdapter(config)
    request = RunRequest(
        goal="分析会员提醒规则",
        workspace=tmp_path,
        adapter="claude",
        environment="local",
        model_id="deepseek",
    )

    spec = adapter.prepare_launch(request, "run-id", "local")

    assert "--model" in spec.args
    assert spec.args[spec.args.index("--model") + 1] == "deepseek-chat"
    assert spec.env["ANTHROPIC_BASE_URL"] == "http://model-gateway:4000"
    assert spec.env["ANTHROPIC_AUTH_TOKEN"] == "runtime-virtual-key-not-provider-key"
    assert "ANTHROPIC_API_KEY" not in spec.env
    assert spec.env["ANTHROPIC_MODEL"] == "deepseek-chat"
    assert spec.permission_policy["gateway"] is True
    assert spec.permission_policy["requested_model"] == "deepseek"
    assert spec.permission_policy["resolved_model"] == "deepseek-chat"
    assert "runtime-virtual-key-not-provider-key" not in str(spec.permission_policy)


def test_claude_gateway_without_token_fails_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RUNTIME_GATEWAY_TOKEN", raising=False)
    config = gateway_config(tmp_path)
    adapter = ClaudeAdapter(config)
    request = RunRequest(
        goal="g", workspace=tmp_path, adapter="claude", environment="local"
    )
    with pytest.raises(PluginUnavailable):
        adapter.prepare_launch(request, "run-id", "local")


def test_missing_gateway_token_is_rejected_at_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RUNTIME_GATEWAY_TOKEN", raising=False)
    config = gateway_config(tmp_path)

    async def scenario() -> None:
        manager = build_manager(config)
        with pytest.raises(PluginUnavailable):
            await manager.submit(
                RunRequest(
                    goal="g", workspace=tmp_path, adapter="claude", environment="local"
                )
            )
        await manager.close()

    asyncio.run(scenario())


def test_settings_token_is_exposed_to_process_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RUNTIME_GATEWAY_TOKEN", raising=False)
    configured = settings.model_copy(
        update={
            "runtime_gateway_token": "from-dotenv",
            "runtime_claude_auth_env_key": "RUNTIME_GATEWAY_TOKEN",
            "runtime_workspace_root": tmp_path,
        }
    )
    runtime_config_from_settings(configured)
    assert os.environ["RUNTIME_GATEWAY_TOKEN"] == "from-dotenv"


def test_model_alias_config_validation(tmp_path: Path) -> None:
    base = gateway_config(tmp_path)
    with pytest.raises(ConfigInvalid):
        replace(base, model_aliases={}, claude_base_url="ftp://gateway").validate()
    with pytest.raises(ConfigInvalid):
        replace(base, claude_auth_env_key="bad-key").validate()


def test_docker_passes_secret_by_name_not_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "runtime-virtual-key-not-provider-key"
    monkeypatch.setenv("RUNTIME_GATEWAY_TOKEN", secret)
    captured: dict[str, object] = {}

    class FakeWriter:
        def write(self, data: bytes) -> None:
            return None

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

    class FakeProcess:
        pid = 4242
        returncode = None
        stdin = FakeWriter()
        stdout = None
        stderr = None

        async def wait(self) -> int:
            return 0

    async def fake_exec(*args: str, **kwargs: object):
        captured["args"] = args
        return FakeProcess()

    monkeypatch.setattr(
        docker_module.asyncio, "create_subprocess_exec", fake_exec, raising=False
    )
    monkeypatch.setattr(
        docker_module.DockerPlugin,
        "_read_cid",
        lambda self, cidfile, process: asyncio.sleep(0, result="abc123"),
    )

    config = gateway_config(tmp_path)
    plugin = docker_module.DockerPlugin(config)
    spec = LaunchSpec(
        cli_id="claude",
        program="claude",
        args=("-p",),
        stdin="g\n",
        workspace=tmp_path,
        env={
            "RUNTIME_GATEWAY_TOKEN": secret,
            "ANTHROPIC_BASE_URL": "http://model-gateway:4000",
            "PYTHONPATH": "/app",
        },
        timeout_seconds=5,
        permission_policy={"source": "test"},
    )

    async def scenario() -> None:
        handle = await plugin.start(spec, "run-id")
        assert await plugin.wait(handle) == 0

    asyncio.run(scenario())
    args = list(captured["args"])
    assert "--env=RUNTIME_GATEWAY_TOKEN" in args
    assert not any(secret in arg for arg in args)
    assert any(arg.startswith("--env-file=") for arg in args)
