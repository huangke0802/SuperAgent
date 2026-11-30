from __future__ import annotations

import asyncio
import stat
import sys
from pathlib import Path

import pytest

from app.core.config import settings
from app.models.presets import cli_seed
from app.runtime.adapters import cli as cli_adapter
from app.runtime.adapters.claude import ClaudeAdapter
from app.runtime.adapters.mock import MockAdapter
from app.runtime.config import runtime_config_from_settings
from app.runtime.config_renderers import API_KEY_ENV, render_cli_config, write_cli_config
from app.runtime.contracts import (
    AdapterCapabilities,
    EnvironmentCapabilities,
    RunRequest,
    SelfCheck,
)
from app.runtime.errors import CapabilityUnsupported, PluginUnavailable
from app.runtime.manager import RuntimeManager

API_KEY = "top-secret-runtime-key"
MODEL = {
    "call_name": "GLM-5.1",
    "call_id": "glm-5.1-id",
    "display_name": "GLM 5.1",
    "context_size": 200000,
    "capabilities": {"reasoning": True},
}
MODELS = [MODEL, {
    "call_name": "MiniMax-M3",
    "call_id": "",
    "display_name": "MiniMax M3",
    "context_size": None,
    "capabilities": {},
}]


def request_for(cli_key: str, workspace: Path) -> RunRequest:
    config_home = workspace / ".cli-home" / cli_key
    return RunRequest(
        goal="请分析任务",
        workspace=workspace,
        adapter=cli_key,
        environment="local",
        cli_key=cli_key,
        config_home=config_home,
        provider_env_ref=API_KEY_ENV,
        model_id=MODEL["call_name"] if cli_key == "claude" else None,
        session_ref="session-ref-1",
        timeout_seconds=30,
        extra_env={API_KEY_ENV: API_KEY, "ANTHROPIC_BASE_URL": "https://example.com"},
    )


@pytest.mark.parametrize("cli_key", ["claude", "kimi", "zcode", "qwen", "qoder"])
def test_config_renderers_are_session_scoped_and_redacted(cli_key, tmp_path) -> None:
    files = render_cli_config(
        cli_key,
        base_url="https://example.com/coding",
        selected=MODEL,
        models=MODELS,
        api_key=API_KEY,
        protocol="anthropic",
    )
    written = write_cli_config(
        tmp_path / "home", files, secret_in_file=cli_key != "kimi"
    )
    assert written
    assert all(path.is_file() for path in written)
    assert all(path.is_relative_to(tmp_path / "home") for path in written)
    contents = "\n".join(path.read_text(encoding="utf-8") for path in written)
    if cli_key == "kimi":
        assert API_KEY not in contents
        assert API_KEY_ENV in contents
    else:
        # Only Kimi has api_key_env; every other CLI gets a 0600 file.
        assert API_KEY in contents
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in written)
    assert "GLM-5.1" in contents
    if cli_key == "zcode":
        cli_file = tmp_path / "home" / ".zcode/cli/config.json"
        assert "GLM-5.1" in cli_file.read_text(encoding="utf-8")
    if cli_key == "kimi":
        text = (tmp_path / "home" / "config.toml").read_text(encoding="utf-8")
        assert 'api_key_env = "SUPERAGENT_API_KEY"' in text
        assert 'call_name = "GLM-5.1"' in text
        assert 'call_id = "glm-5.1-id"' in text
        assert "context_size = 200000" in text
        assert "reasoning" in text
        assert 'default_model = "GLM-5.1"' in text
    if cli_key in {"claude", "qwen", "qoder"}:
        settings = tmp_path / "home" / "settings.json"
        assert settings.is_file()


@pytest.mark.parametrize(
    ("cli_key", "program", "expected_args", "expected_env"),
    [
        (
            "claude",
            "claude",
            ("-p", "--output-format=stream-json", "--verbose", "--model", "GLM-5.1"),
            "CLAUDE_CONFIG_DIR",
        ),
        ("kimi", "kimi", ("-p", "-c", "session-ref-1"), "KIMI_CODE_HOME"),
        ("zcode", "zcode", ("--prompt", "请分析任务", "--mode", "yolo"), "HOME"),
        (
            "qwen",
            "qwen",
            ("-p", "--output-format", "stream-json"),
            "QWEN_CONFIG_DIR",
        ),
        (
            "qoder",
            "qodercn",
            ("-p", "--output-format", "stream-json", "-r", "session-ref-1"),
            "QODERCN_CONFIG_DIR",
        ),
    ],
)
def test_cli_adapters_build_headless_launch_specs(
    cli_key, program, expected_args, expected_env, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        cli_adapter, "engine_program", lambda key: cli_seed(key).program  # noqa: ARG005
    )
    config = runtime_config_from_settings(settings)
    factory = cli_adapter.ClaudeCliAdapter if cli_key == "claude" else None
    if cli_key in {"kimi", "zcode"}:
        adapter = cli_adapter.TextCliAdapter(config, cli_key)
    elif factory is not None:
        adapter = factory(config)
    elif cli_key == "qwen":
        adapter = cli_adapter.QwenAdapter(config)
    else:
        adapter = cli_adapter.QoderAdapter(config)

    request = request_for(cli_key, tmp_path)
    spec = adapter.prepare_launch(request, "run-1", "local")
    assert spec.cli_id == cli_key
    assert spec.program == program
    assert all(arg in spec.args for arg in expected_args)
    assert spec.env[expected_env] == str(request.config_home)
    assert spec.env[API_KEY_ENV] == API_KEY
    assert API_KEY not in spec.args
    if cli_key != "zcode":
        assert "请分析任务" in spec.stdin
        assert "请分析任务" not in spec.args
    else:
        assert "请分析任务" in spec.args
    assert spec.timeout_seconds == 30


def test_docker_config_home_is_mapped_into_workspace(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        cli_adapter, "engine_program", lambda key: cli_seed(key).program  # noqa: ARG005
    )
    config = runtime_config_from_settings(settings)
    request = request_for("claude", tmp_path)
    spec = cli_adapter.ClaudeCliAdapter(config).prepare_launch(request, "run-2", "docker")
    assert spec.env["CLAUDE_CONFIG_DIR"] == "/workspace/.cli-home/claude"


def test_mock_adapter_keeps_original_default_behavior(tmp_path) -> None:
    config = runtime_config_from_settings(settings)
    spec = MockAdapter(config).prepare_launch(
        RunRequest(
            goal="goal",
            workspace=tmp_path,
            adapter="mock",
            environment="local",
            cli_key="local",
        ),
        "run-3",
        "local",
    )
    assert spec.cli_id == "mock"
    assert spec.program == sys.executable
    assert spec.args[:3] == ("-m", "app.runtime.mock_cli", "--scenario")
    assert spec.stdin == "goal\n"


class _Adapter:
    def __init__(self, name: str) -> None:
        self.capabilities = AdapterCapabilities(name=name, supports_model_id=True)
        self.name = name


class _Plugin:
    name = "local"
    capabilities = EnvironmentCapabilities(name="local")

    def validate_workspace(self, path: Path) -> Path:  # noqa: ARG002
        return path

    def self_check(self) -> SelfCheck:
        return SelfCheck(
            name="local",
            registered=True,
            available=True,
            config_valid=True,
            external_dependency="none",
            detail="ok",
        )


def test_runtime_validation_uses_cli_engine_program(monkeypatch) -> None:
    config = runtime_config_from_settings(settings)
    manager = RuntimeManager(config, {}, {})
    monkeypatch.setattr("app.runtime.manager.shutil.which", lambda _program: "/usr/bin/qwen")
    request = RunRequest(
        goal="goal",
        workspace=Path("/tmp"),
        adapter="qwen",
        environment="local",
        cli_key="qwen",
    )
    asyncio.run(manager._validate(request, _Adapter("qwen"), _Plugin()))

    monkeypatch.setattr("app.runtime.manager.shutil.which", lambda _program: None)
    with pytest.raises(PluginUnavailable):
        asyncio.run(manager._validate(request, _Adapter("qwen"), _Plugin()))


def test_runtime_rejects_unknown_cli_factory(monkeypatch) -> None:
    config = runtime_config_from_settings(settings)
    manager = RuntimeManager(config, {}, {})
    monkeypatch.setattr("app.runtime.manager.shutil.which", lambda _program: "/usr/bin/claude")
    request = RunRequest(
        goal="goal",
        workspace=Path("/tmp"),
        adapter="tianyi",
        environment="local",
        cli_key="tianyi",
    )
    with pytest.raises(CapabilityUnsupported):
        asyncio.run(manager._validate(request, _Adapter("claude"), _Plugin()))


def test_claude_parser_still_parses_reference_fixture() -> None:
    fixture = Path(__file__).parent / "fixtures" / "claude_stream.jsonl"
    adapter = ClaudeAdapter(runtime_config_from_settings(settings))
    events: list[object] = []
    for line in fixture.read_text(encoding="utf-8").splitlines():
        events.extend(adapter.feed("stdout", (line + "\n").encode("utf-8")))
    result = adapter.finish(0)
    assert result.kind == "result"
    assert result.result_text
    assert events
