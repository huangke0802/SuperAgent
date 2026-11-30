from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

from app.core.config import settings
from app.runtime.adapters.claude import ClaudeAdapter
from app.runtime.config import runtime_config_from_settings
from app.runtime.contracts import (
    AdapterCapabilities,
    EnvironmentCapabilities,
    RunRequest,
    SelfCheck,
)
from app.runtime.errors import CapabilityUnsupported
from app.runtime.manager import RuntimeManager

MODEL_ID = "db-selected-model"


def test_claude_adapter_merges_db_env_after_whitelist() -> None:
    config = runtime_config_from_settings(settings)
    adapter = ClaudeAdapter(config)
    request = RunRequest(
        goal="goal",
        workspace=Path("/tmp"),
        adapter="claude",
        environment="local",
        model_id=MODEL_ID,
        extra_env={
            "ANTHROPIC_AUTH_TOKEN": "db-token",
            "ANTHROPIC_BASE_URL": "https://db.example.com",
            "ANTHROPIC_MODEL": MODEL_ID,
        },
    )
    spec = adapter.prepare_launch(request, "run-id", "local")
    assert spec.env["ANTHROPIC_AUTH_TOKEN"] == "db-token"
    assert spec.env["ANTHROPIC_BASE_URL"] == "https://db.example.com"
    assert spec.env["ANTHROPIC_MODEL"] == MODEL_ID
    assert f"--model={MODEL_ID}" not in spec.args
    assert "--model" in spec.args and MODEL_ID in spec.args


class _Adapter:
    name = "claude"
    capabilities = AdapterCapabilities(name="claude", supports_model_id=True)


class _Plugin:
    capabilities = EnvironmentCapabilities(name="local")
    name = "local"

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


def test_runtime_validation_prefers_request_allowlist(monkeypatch) -> None:
    config = runtime_config_from_settings(settings)
    monkeypatch.setattr("app.runtime.manager.shutil.which", lambda _program: "/usr/bin/claude")
    manager = RuntimeManager(config, {}, {})

    request = RunRequest(
        goal="goal",
        workspace=Path("/tmp"),
        adapter="claude",
        environment="local",
        model_id=MODEL_ID,
        allowed_model_ids=[MODEL_ID],
    )
    asyncio.run(manager._validate(request, _Adapter(), _Plugin()))

    denied = replace(request, allowed_model_ids=["another-model"])
    try:
        asyncio.run(manager._validate(denied, _Adapter(), _Plugin()))
    except CapabilityUnsupported:
        pass
    else:
        raise AssertionError("request allowlist was not enforced")

    fallback = replace(request, allowed_model_ids=None)
    try:
        asyncio.run(manager._validate(fallback, _Adapter(), _Plugin()))
    except CapabilityUnsupported:
        pass
    else:
        raise AssertionError("config allowlist was not used as fallback")
