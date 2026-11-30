from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..auth.context import identity_for
from ..core.config import APP_ROOT, Settings
from ..runtime.config import RuntimeConfig

RESULT_DIR = "output"
# Pages of saved events: default and largest page the API hands out.
EVENTS_PAGE_DEFAULT = 50
EVENTS_PAGE_MAX = 100
# Longest identifier of an input template the API accepts.
MAX_TEMPLATE_ID = 64

KIB = 1024
MIB = 1024 * KIB


@dataclass(frozen=True)
class TaskConfig:
    """What the task service needs. Fixed server-side, like the chat config.

    `timeout_seconds` is the total time limit of one run. It comes from the same
    Runtime setting the CLI launch uses, so the Runtime timeout and the Watchdog
    never disagree.
    """

    default_identity_id: str
    adapter: str
    environment: str
    model_id: str | None
    workspace_root: Path
    timeout_seconds: float
    max_concurrency: int
    template_root: Path | None
    max_title_chars: int = 200
    max_goal_bytes: int = 32 * KIB
    max_acceptance_bytes: int = 32 * KIB
    max_result_bytes: int = MIB
    max_events_bytes: int = MIB
    max_file_bytes: int = 5 * MIB
    max_files: int = 20
    max_template_bytes: int = 10 * MIB
    max_review_bytes: int = 8 * KIB
    max_preview_bytes: int = 200 * KIB
    # Watchdog and stop handling.
    stall_seconds: float = 120.0
    stop_grace_seconds: float = 10.0
    startup_deadline_seconds: float = 30.0
    # Bounded retries of one database write, and the pause between them.
    save_attempts: int = 3
    save_retry_seconds: float = 1.0
    # Tool authorization of this deployment, kept in the run's configuration snapshot.
    permission_mode: str = "default"
    allowed_tools: tuple[str, ...] = ()
    allowed_env_keys: tuple[str, ...] = ()

    @property
    def identity_id(self) -> str:
        return identity_for(self.default_identity_id)

    @property
    def workspace_base(self) -> Path:
        return self.workspace_root / "tasks"

    @property
    def artifact_root(self) -> Path:
        return self.workspace_root / "artifacts" / "tasks"


def task_config_from(settings: Settings, runtime_config: RuntimeConfig) -> TaskConfig:
    """Task limits from settings. The CLI, the environment and the time limit come
    from the Runtime: the Runtime timeout and the Watchdog use the same number."""
    allowed_models = sorted(runtime_config.allowed_model_ids)
    # `APP_ROOT` holds the `app` package: `backend/` in the repository, `/app` in the image.
    root = Path(settings.task_template_root).expanduser()
    if not root.is_absolute():
        root = APP_ROOT / root
    return TaskConfig(
        default_identity_id=settings.chat_identity_id,
        adapter=runtime_config.adapter_name,
        environment=runtime_config.environment_name,
        model_id=allowed_models[0] if len(allowed_models) == 1 else None,
        workspace_root=runtime_config.workspace_root,
        timeout_seconds=float(runtime_config.timeout_seconds),
        max_concurrency=settings.task_max_concurrency,
        template_root=root,
        max_title_chars=settings.task_max_title_chars,
        max_goal_bytes=settings.task_max_goal_bytes,
        max_acceptance_bytes=settings.task_max_acceptance_bytes,
        max_result_bytes=settings.task_max_result_bytes,
        max_events_bytes=settings.task_max_events_bytes,
        max_file_bytes=settings.task_max_file_bytes,
        max_files=settings.task_max_files,
        max_template_bytes=settings.task_max_template_bytes,
        max_review_bytes=settings.task_max_review_bytes,
        max_preview_bytes=settings.task_max_preview_bytes,
        stall_seconds=settings.task_watchdog_stall_seconds,
        stop_grace_seconds=settings.task_stop_grace_seconds,
        startup_deadline_seconds=settings.task_startup_deadline_seconds,
        save_attempts=settings.task_save_max_attempts,
        save_retry_seconds=settings.task_save_retry_seconds,
        permission_mode=runtime_config.claude_permission_mode,
        allowed_tools=runtime_config.claude_allowed_tools,
        allowed_env_keys=runtime_config.allow_env_keys,
    )
