from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..auth.context import identity_for
from ..core.config import Settings
from ..tasks.config import KIB, TaskConfig

RUNS_PAGE_DEFAULT = 20
RUNS_PAGE_MAX = 100


@dataclass(frozen=True)
class AutomationConfig:
    """Server-owned identity and input limits. The browser chooses none of them."""

    default_identity_id: str
    template_root: Path | None
    max_name_chars: int = 200
    max_goal_bytes: int = 32 * KIB
    max_acceptance_bytes: int = 32 * KIB
    max_review_note_chars: int = 2000
    scan_batch: int = 20

    @property
    def identity_id(self) -> str:
        return identity_for(self.default_identity_id)


def automation_config_from(settings: Settings, task_cfg: TaskConfig) -> AutomationConfig:
    return AutomationConfig(
        default_identity_id=task_cfg.default_identity_id,
        template_root=task_cfg.template_root,
        max_name_chars=task_cfg.max_title_chars,
        max_goal_bytes=task_cfg.max_goal_bytes,
        max_acceptance_bytes=task_cfg.max_acceptance_bytes,
        max_review_note_chars=settings.automation_max_review_note_chars,
        scan_batch=settings.automation_scan_batch,
    )
