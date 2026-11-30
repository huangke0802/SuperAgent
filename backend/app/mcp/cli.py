"""Per-run Claude MCP configuration. The token itself only lives in env."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

ENV_TOKEN = "SUPERAGENT_MCP_TOKEN"
ENV_URL = "SUPERAGENT_MCP_URL"
ENV_TOOLS = "SUPERAGENT_MCP_TOOLS"
CONFIG_NAME = ".mcp.json"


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


def prepare_cli_config(workspace: Path, public_url: str, server_name: str = "superagent") -> RunCliConfig:
    """Write an isolated project-scoped `.mcp.json` referencing an env var."""
    path = workspace / CONFIG_NAME
    previous: bytes | None = None
    mode: int | None = None
    if path.exists():
        try:
            previous = path.read_bytes()
            mode = path.stat().st_mode & 0o777
        except OSError:
            previous, mode = None, None
    content = {
        "mcpServers": {
            server_name: {
                "type": "http",
                "url": public_url,
                "headers": {"Authorization": f"Bearer ${{{ENV_TOKEN}}}"},
            }
        }
    }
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
