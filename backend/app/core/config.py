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
    runtime_cli_image: str = "superagent-runtime-cli:local"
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

    # 08 Tasks. One instance, one process: `task_max_concurrency` Worker slots,
    # each running one task at a time. Never run several replicas or workers.
    task_max_concurrency: int = Field(default=2, ge=1, le=16)
    task_schedule_interval_seconds: float = Field(default=5.0, gt=0, le=300)
    task_watchdog_enabled: bool = True
    task_watchdog_interval_seconds: float = Field(default=30.0, gt=0, le=3600)
    # A run with no new Runtime event for this long gets one reminder; it is not stopped.
    task_watchdog_stall_seconds: float = Field(default=120.0, gt=0, le=86400)
    # How long a stop may stay unconfirmed before the run is `interrupted`.
    task_stop_grace_seconds: float = Field(default=10.0, gt=0, le=600)
    # No Runtime handle within this time: the run is `interrupted`.
    task_startup_deadline_seconds: float = Field(default=30.0, gt=0, le=600)
    # Bounded retries of one database write, and the pause between them.
    task_save_max_attempts: int = Field(default=3, ge=1, le=10)
    task_save_retry_seconds: float = Field(default=1.0, ge=0, le=60)
    # Input limits.
    task_max_title_chars: int = Field(default=200, ge=1, le=1000)
    task_max_goal_bytes: int = Field(default=32 * 1024, ge=1024, le=1024 * 1024)
    task_max_acceptance_bytes: int = Field(default=32 * 1024, ge=1024, le=1024 * 1024)
    # Read-only directory of allowed input templates; each subdirectory is one.
    task_template_root: str = "task-templates"
    task_max_template_bytes: int = Field(default=10 * 1024 * 1024, ge=1)
    # What one run may save.
    task_max_result_bytes: int = Field(default=1024 * 1024, ge=1024)
    task_max_events_bytes: int = Field(default=1024 * 1024, ge=1024)
    task_max_file_bytes: int = Field(default=5 * 1024 * 1024, ge=1)
    task_max_files: int = Field(default=20, ge=1, le=1000)
    task_max_review_bytes: int = Field(default=8 * 1024, ge=1)
    task_max_preview_bytes: int = Field(default=200 * 1024, ge=1024)

    # 09 Automation: one scanner in the same process; it only creates Tasks.
    automation_scan_interval_seconds: float = Field(default=30.0, gt=0, le=3600)
    automation_scan_batch: int = Field(default=20, ge=1, le=200)
    automation_max_review_note_chars: int = Field(default=2000, ge=1, le=2000)

    # 10 Auth: organization logins and session cookies. Passwords are never
    # configured here except the optional bootstrap value, which is hashed at
    # startup and must be changed on first login.
    auth_enabled: bool = True
    auth_session_ttl_seconds: int = Field(default=86400, ge=1, le=30 * 86400)
    auth_cookie_secure: bool = False
    auth_bootstrap_username: str = Field(default="admin", min_length=1, max_length=64)
    auth_bootstrap_password: str = ""

    # 11 Model configuration. API keys are encrypted at rest; the secret is
    # never logged or returned to the browser. Empty secret derives the key
    # from DB_PASSWORD + SERVICE_NAME instead (see app/models/crypto.py).
    model_api_key_secret: str = ""
    model_fetch_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    model_max_response_bytes: int = Field(default=1024 * 1024, ge=1024)
    model_catalog_max: int = Field(default=500, ge=1, le=10000)
    # Test-only escape hatch for httpx.MockTransport against localhost URLs.
    model_allow_localhost_http: bool = False

    # 12 MCP and Skills. The grant is only valid for one chat run; the draft
    # stays usable until its own, shorter deadline. Host/Origin allow-lists
    # protect the mounted Streamable HTTP endpoint from DNS rebinding.
    mcp_grant_ttl_seconds: float = Field(default=300.0, gt=0, le=86400)
    mcp_draft_ttl_seconds: float = Field(default=3600.0, gt=0, le=7 * 86400)
    mcp_public_url: str = "http://127.0.0.1:8000/mcp"
    mcp_allowed_hosts: str = "127.0.0.1,localhost,127.0.0.1:*,localhost:*"
    mcp_allowed_origins: str = "http://127.0.0.1:*,http://localhost:*"

    # 13 External connectors. The credential secret is a dedicated deployment
    # key: it is never the database password and never committed. Without it
    # a personal token cannot be saved or used; there is no plaintext
    # fallback. `connector_allow_localhost_http` only relaxes the scheme for
    # the local teaching MCP server; it is not a global switch and it never
    # opens the private-network boundary.
    connector_encryption_secret: str = ""
    connector_allow_localhost_http: bool = False
    connector_allowed_hosts: str = ""
    connector_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    connector_read_timeout_seconds: float = Field(default=20.0, gt=0, le=300)
    connector_max_response_bytes: int = Field(default=1024 * 1024, ge=1024)
    connector_max_discovery_tools: int = Field(default=100, ge=1, le=1000)
    # Which connectors Chat and Task may use. Empty means "no connector is
    # injected"; a connector never enters a run without being listed here.
    connector_chat_allowed: str = ""
    connector_task_allowed: str = ""

    # 13 Inbox. Mock-only teaching source; all policies default to closed.
    inbox_mock_enabled: bool = False
    inbox_scan_interval_seconds: float = Field(default=5.0, gt=0, le=3600)
    inbox_p1_waiting_duration_seconds: float = Field(default=3600.0, ge=0, le=86400)
    inbox_p2_waiting_duration_seconds: float = Field(default=86400.0, ge=0, le=30 * 86400)
    inbox_max_batch_events: int = Field(default=50, ge=1, le=50)
    inbox_max_batch_bytes: int = Field(default=64 * 1024, ge=4096)
    inbox_max_text_bytes: int = Field(default=32 * 1024, ge=1024, le=1024 * 1024)
    inbox_max_attempts: int = Field(default=3, ge=1, le=3)
    inbox_retry_backoff_seconds: str = "60,300"
    inbox_draft_ttl_seconds: float = Field(default=1800.0, gt=0, le=7 * 86400)
    inbox_auto_create_enabled: bool = False
    inbox_advancement_enabled: bool = False
    inbox_max_advancements_per_day: int = Field(default=10, ge=1, le=1000)
    inbox_track_interval_seconds: float = Field(default=10.0, gt=0, le=3600)

    # 15 Cost governance. Sensitive-text checks always run; routing and Token
    # reservation need the 0017 tables and are switched off until configured.
    cost_admission_enabled: bool = False
    # IANA zone used to derive the monthly quota period; fixed for the period.
    cost_timezone: str = "UTC"

    def database_url(self) -> str:
        user = quote_plus(self.db_user)
        password = quote_plus(self.db_password)
        return (
            f"mysql+pymysql://{user}:{password}@{self.db_host}:{self.db_port}/"
            f"{self.db_name}?charset=utf8mb4"
        )


settings = Settings()
