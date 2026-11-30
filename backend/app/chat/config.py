from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ChatConfig:
    identity_id: str
    agent_id: str
    default_title: str
    max_message_bytes: int
    max_reply_bytes: int
    save_max_attempts: int
    adapter: str
    environment: str
    timeout_seconds: float
    model_id: str | None
    permission_mode: str
    workspace_root: Path
    resume_supported: bool
    cli_env_key: str

    @property
    def workspace_base(self) -> Path:
        return self.workspace_root / "chat"
