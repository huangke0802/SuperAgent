from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from app.core.config import PROJECT_ROOT, Settings

from .errors import ConfigInvalid


def _csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _aliases(value: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in _csv(value):
        if "=" not in item:
            raise ConfigInvalid(f"invalid model alias: {item}")
        logical, actual = (part.strip() for part in item.split("=", 1))
        if not logical or not actual:
            raise ConfigInvalid(f"invalid model alias: {item}")
        result[logical] = actual
    return result


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    adapter_name: str
    environment_name: str
    workspace_root: Path
    timeout_seconds: float
    event_buffer_bytes: int
    output_limit_bytes: int
    protocol_limit_bytes: int
    stop_grace_seconds: float
    force_grace_seconds: float
    retention_seconds: float
    reaper_interval_seconds: float
    docker_image: str
    docker_network: str
    docker_memory: str
    docker_cpus: str
    docker_pids_limit: int
    allow_env_keys: tuple[str, ...]
    allowed_model_ids: frozenset[str]
    claude_program: str
    claude_permission_mode: str
    claude_allowed_tools: tuple[str, ...]
    claude_include_partial_messages: bool
    claude_base_url: str
    claude_auth_env_key: str
    claude_default_model: str
    model_aliases: dict[str, str]
    mock_scenario: str

    def validate(self) -> None:
        if self.event_buffer_bytes < self.output_limit_bytes:
            raise ConfigInvalid("event buffer must not be smaller than one output event")
        if self.protocol_limit_bytes < self.output_limit_bytes:
            raise ConfigInvalid("protocol record limit must not be smaller than output limit")
        if not self.workspace_root.is_absolute():
            raise ConfigInvalid("workspace root must resolve to an absolute path")
        if self.docker_network.lower() == "host":
            raise ConfigInvalid("host network is not allowed for runtime containers")
        if any(key.startswith(" ") or not key for key in self.allow_env_keys):
            raise ConfigInvalid("invalid environment variable whitelist")
        if not self.claude_auth_env_key.isidentifier() or not self.claude_auth_env_key.isupper():
            raise ConfigInvalid("gateway token environment key must be an uppercase identifier")
        if self.claude_base_url and not self.claude_base_url.startswith(("http://", "https://")):
            raise ConfigInvalid("gateway base URL must start with http:// or https://")


def runtime_config_from_settings(settings: Settings) -> RuntimeConfig:
    root = Path(settings.runtime_workspace_root).expanduser()
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    token_key = settings.runtime_claude_auth_env_key.strip()
    if settings.runtime_gateway_token and token_key and not os.environ.get(token_key):
        os.environ[token_key] = settings.runtime_gateway_token
    config = RuntimeConfig(
        adapter_name=settings.runtime_adapter,
        environment_name=settings.runtime_environment,
        workspace_root=root.resolve(),
        timeout_seconds=float(settings.runtime_timeout_seconds),
        event_buffer_bytes=int(settings.runtime_event_buffer_bytes),
        output_limit_bytes=int(settings.runtime_output_limit_bytes),
        protocol_limit_bytes=int(settings.runtime_protocol_limit_bytes),
        stop_grace_seconds=float(settings.runtime_stop_grace_seconds),
        force_grace_seconds=float(settings.runtime_force_grace_seconds),
        retention_seconds=float(settings.runtime_retention_seconds),
        reaper_interval_seconds=float(settings.runtime_reaper_interval_seconds),
        docker_image=settings.runtime_docker_image,
        docker_network=settings.runtime_docker_network,
        docker_memory=settings.runtime_docker_memory,
        docker_cpus=settings.runtime_docker_cpus,
        docker_pids_limit=int(settings.runtime_docker_pids_limit),
        allow_env_keys=_csv(settings.runtime_allow_env_keys),
        allowed_model_ids=frozenset(_csv(settings.runtime_allowed_model_ids)),
        claude_program=settings.runtime_claude_program,
        claude_permission_mode=settings.runtime_claude_permission_mode,
        claude_allowed_tools=_csv(settings.runtime_claude_allowed_tools),
        claude_include_partial_messages=bool(
            settings.runtime_claude_include_partial_messages
        ),
        claude_base_url=settings.runtime_claude_base_url.strip(),
        claude_auth_env_key=settings.runtime_claude_auth_env_key.strip(),
        claude_default_model=settings.runtime_claude_default_model.strip(),
        model_aliases=_aliases(settings.runtime_model_aliases),
        mock_scenario=settings.runtime_mock_scenario,
    )
    config.validate()
    return config
