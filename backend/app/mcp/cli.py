"""Per-run MCP configuration. The token itself only lives in env.

The internal MCP server of lesson 10 and the external connectors of lesson 13
share one `.mcp.json` in the run workspace. Every server key is unique, so the
external tool namespace never replaces the internal one, and every secret is
referenced through an environment variable instead of being written to disk.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

ENV_TOKEN = "SUPERAGENT_MCP_TOKEN"
ENV_URL = "SUPERAGENT_MCP_URL"
ENV_TOOLS = "SUPERAGENT_MCP_TOOLS"
CONFIG_NAME = ".mcp.json"

# The prefix of the per-connector token variables.
CONNECTOR_ENV_PREFIX = "SUPERAGENT_CONNECTOR_TOKEN_"


@dataclass(frozen=True)
class RunCliConfig:
    path: Path | None
    _previous: bytes | None
    _mode: int | None

    def cleanup(self) -> None:
        """Restore a pre-existing file byte-for-byte, otherwise remove ours."""
        if self.path is None:
            return
        try:
            if self._previous is None:
                self.path.unlink(missing_ok=True)
            else:
                self.path.write_bytes(self._previous)
                if self._mode is not None:
                    os.chmod(self.path, self._mode)
        except OSError:
            # The file lives inside the run workspace; a failed clean-up must
            # never change the run result. The next run rewrites its own config.
            pass


def connector_env_key(server_key: str) -> str:
    """The environment variable that holds one connector's token."""
    safe = "".join(char if char.isalnum() else "_" for char in server_key).upper()
    return f"{CONNECTOR_ENV_PREFIX}{safe}"


def prepare_cli_config(
    workspace: Path,
    public_url: str,
    server_name: str = "superagent",
    extra_servers: dict[str, dict[str, object]] | None = None,
) -> RunCliConfig:
    """Write an isolated project-scoped `.mcp.json` referencing env vars.

    `extra_servers` holds the external connectors of this run. Their keys are
    already prefixed, so two connectors with the same tool names cannot
    collide and the internal server name stays reserved.
    """
    path = workspace / CONFIG_NAME
    previous: bytes | None = None
    mode: int | None = None
    if path.exists():
        try:
            previous = path.read_bytes()
            mode = path.stat().st_mode & 0o777
        except OSError:
            previous, mode = None, None
    servers: dict[str, object] = {
        server_name: {
            "type": "http",
            "url": public_url,
            "headers": {"Authorization": f"Bearer ${{{ENV_TOKEN}}}"},
        }
    }
    for key, spec in (extra_servers or {}).items():
        if key == server_name:
            # The internal namespace is never replaced.
            continue
        servers[key] = spec
    content = {"mcpServers": servers}
    path.write_text(
        json.dumps(content, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    os.chmod(path, 0o600)
    return RunCliConfig(path=path, _previous=previous, _mode=mode)


def mcp_env(token: str, public_url: str, allowed_tools: tuple[str, ...]) -> dict[str, str]:
    return {
        ENV_TOKEN: token,
        ENV_URL: public_url,
        ENV_TOOLS: ",".join(allowed_tools),
    }


def connector_env(
    server_key: str,
    token: str | None,
    endpoint: str,
    tools: tuple[str, ...],
) -> dict[str, str]:
    """The environment of one external connector.

    The token is passed through the environment, never through the config
    file and never through a command-line argument.
    """
    env = {
        f"{connector_env_key(server_key)}_URL": endpoint,
        f"{connector_env_key(server_key)}_TOOLS": ",".join(tools),
    }
    if token:
        env[connector_env_key(server_key)] = token
    return env


def connector_server_spec(
    server_key: str,
    endpoint: str,
    *,
    with_auth: bool,
) -> dict[str, object]:
    """The `.mcp.json` entry of one external connector."""
    spec: dict[str, object] = {"type": "http", "url": endpoint}
    if with_auth:
        spec["headers"] = {
            "Authorization": f"Bearer ${{{connector_env_key(server_key)}}}"
        }
    return spec
