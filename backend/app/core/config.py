from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
# The directory that holds the `app` package: `backend/` in the repository,
# `/app` in the backend image. Use it (not PROJECT_ROOT) for anything a child
# process must import; the image does not keep the repository layout.
APP_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Configuration shared by the API and Alembic.

    Environment variables always take precedence over the values in the
    project-root .env file, which is what Compose relies on.
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    service_name: str = "superagent-api"
    db_host: str = "127.0.0.1"
    db_port: int = Field(default=3307, ge=1, le=65535)
    db_name: str = "superagent"
    db_user: str = "superagent"
    db_password: str = "local-dev-password"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    runtime_adapter: Literal["mock", "claude"] = "mock"
    runtime_environment: Literal["local", "docker"] = "local"
    runtime_workspace_root: str = str(PROJECT_ROOT / ".runtime-workspaces")
    runtime_timeout_seconds: float = Field(default=120.0, gt=0, le=86400)
    runtime_event_buffer_bytes: int = Field(default=1024 * 1024, gt=0)
    runtime_output_limit_bytes: int = Field(default=64 * 1024, gt=0)
    runtime_protocol_limit_bytes: int = Field(default=4 * 1024 * 1024, gt=0)
    runtime_stop_grace_seconds: float = Field(default=5.0, ge=0, le=60)
    runtime_force_grace_seconds: float = Field(default=5.0, ge=0, le=60)
    runtime_retention_seconds: float = Field(default=600.0, ge=0)
    runtime_docker_image: str = "superagent-runtime-mock:local"
    runtime_docker_network: str = "none"
    runtime_docker_memory: str = "512m"
    runtime_docker_cpus: str = "1.0"
    runtime_docker_pids_limit: int = Field(default=128, gt=0)
    runtime_allow_env_keys: str = ""
    runtime_allowed_model_ids: str = ""
    runtime_claude_program: str = "claude"
    runtime_claude_permission_mode: Literal["default", "plan", "acceptEdits"] = "default"
    runtime_claude_allowed_tools: str = ""
    runtime_claude_include_partial_messages: bool = True
    runtime_mock_scenario: str = "success"
    runtime_reaper_interval_seconds: float = Field(default=30.0, gt=0, le=3600)

    # 07 Chat. The identity and the Agent are fixed server-side values for the
    # trusted single-instance teaching environment; the browser cannot choose them.
    chat_identity_id: str = Field(default="local-dev", min_length=1, max_length=64)
    chat_agent_id: str = Field(default="superagent-default", min_length=1, max_length=64)
    chat_default_title: str = Field(default="新对话", min_length=1, max_length=60)
    chat_max_message_bytes: int = Field(default=32 * 1024, ge=1, le=1024 * 1024)
    chat_max_reply_bytes: int = Field(default=1024 * 1024, ge=1024)
    chat_sse_queue_events: int = Field(default=256, ge=1)
    chat_sse_queue_bytes: int = Field(default=1024 * 1024, ge=4096)
    chat_save_max_attempts: int = Field(default=3, ge=1, le=10)
    chat_heartbeat_seconds: float = Field(default=15.0, gt=0, le=120)

    def database_url(self) -> str:
        user = quote_plus(self.db_user)
        password = quote_plus(self.db_password)
        return (
            f"mysql+pymysql://{user}:{password}@{self.db_host}:{self.db_port}/"
            f"{self.db_name}?charset=utf8mb4"
        )


settings = Settings()
