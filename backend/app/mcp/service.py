"""MCP tool operations. Every identity comes from the verified grant."""

from __future__ import annotations

from contextvars import Token
from typing import Any

from sqlalchemy import select

from ..auth.context import current_identity
from ..db import session as db_session
from ..db.models import Task, utc_now
from ..tasks.errors import TaskError
from ..tasks.service import TaskService
from ..tasks.storage import TaskDraft
from .config import McpConfig
from .errors import DraftError
from .storage import (
    GrantContext,
    cancel_draft,
    confirm_draft,
    consume_draft,
    create_draft,
    get_draft,
    list_drafts,
)

DRAFT_INPUT_KEYS = frozenset(
    {"title", "goal", "acceptance_criteria", "input_template_id"}
)


class McpService:
    """Application logic behind the four MCP tools and the draft HTTP API."""

    def __init__(self, cfg: McpConfig, tasks: TaskService) -> None:
        self.cfg = cfg
        self.tasks = tasks

    # ----- MCP tools -----------------------------------------------------

    def prepare_task(self, grant: GrantContext, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise TaskError(422, "VALIDATION_ERROR", "任务信息不完整或格式不正确")
        filtered = {key: value for key, value in payload.items() if key in DRAFT_INPUT_KEYS}
        draft = self.tasks._prepare_draft(filtered)
        with db_session.SessionLocal() as db, db.begin():
            row = create_draft(
                db,
                identity_id=grant.identity_id,
                agent_id=grant.agent_id,
                session_id=grant.session_id,
                source_chat_run_id=grant.chat_run_id,
                draft=draft,
                ttl_seconds=self.cfg.draft_ttl_seconds,
            )
            return {
                "draft_id": row.id,
                "status": row.status,
                "expires_at": row.expires_at.isoformat(),
            }

    def create_task(self, grant: GrantContext, draft_id: str) -> dict[str, Any]:
        """Create exactly one Task from the stored draft inside one transaction."""
        if grant.draft_id is not None and grant.draft_id != draft_id:
            raise DraftError(403, "tool_not_allowed", "此轮 MCP 凭据未绑定该草案")
        with db_session.SessionLocal() as db, db.begin():
            row = get_draft(db, grant.identity_id, draft_id, for_update=True)
            # Read the clock only after the row lock so an expired draft cannot
            # be consumed by a caller that waited behind another transaction.
            now = utc_now()
            if row.session_id != grant.session_id:
                raise DraftError(403, "tool_not_allowed", "此轮 MCP 凭据未绑定该会话")
            if row.status == "consumed" and row.task_id:
                task = db.get(Task, row.task_id)
                if task is None:
                    raise DraftError(409, "draft_consumed", "草案已被使用")
                return {
                    "draft_id": row.id,
                    "task_id": task.id,
                    "status": task.status,
                }
            original = TaskDraft(
                title=row.title,
                goal=row.goal,
                acceptance_criteria=tuple(row.acceptance_criteria or ()),
                source_session_id=row.session_id,
                input_template_id=row.input_template_id,
            )
            # `create_in` resolves the tenant from the request context; bind it
            # explicitly to the verified grant, never to tool arguments.
            context_token: Token[str | None] = current_identity.set(grant.identity_id)
            try:
                task = self.tasks.create_in(db, original)
            finally:
                current_identity.reset(context_token)
            consumed = consume_draft(db, grant.identity_id, draft_id, task, grant.chat_run_id, now)
            result = {
                "draft_id": consumed.id,
                "task_id": task.id,
                "status": task.status,
            }
        # Commit happened first: waking is only a hint and is safe to repeat.
        self.tasks.wake()
        return result

    def list_tasks(self, grant: GrantContext, page: int, limit: int) -> dict[str, Any]:
        offset = (page - 1) * limit
        with db_session.SessionLocal() as db:
            rows = db.scalars(
                select(Task)
                .where(Task.identity_id == grant.identity_id)
                .order_by(Task.created_at.desc(), Task.id.desc())
                .offset(offset)
                .limit(limit)
            ).all()
        return {
            "tasks": [
                {
                    "task_id": row.id,
                    "title": row.title,
                    "status": row.status,
                    "stop_requested": row.stop_requested,
                    "created_at": row.created_at.isoformat(),
                    "updated_at": row.updated_at.isoformat(),
                    "input_template_id": row.input_template_id,
                }
                for row in rows
            ],
            "page": page,
            "limit": limit,
        }

    def get_task(self, grant: GrantContext, task_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            row = db.scalar(
                select(Task).where(Task.id == task_id, Task.identity_id == grant.identity_id)
            )
        if row is None:
            raise TaskError(404, "TASK_NOT_FOUND", "任务不存在")
        return {
            "task_id": row.id,
            "title": row.title,
            "status": row.status,
            "stop_requested": row.stop_requested,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
            "input_template_id": row.input_template_id,
            "review_status": row.review_status,
        }

    # ----- draft HTTP API ------------------------------------------------

    def drafts(self, identity_id: str, session_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return {"drafts": list_drafts(db, identity_id, session_id)}

    def confirm(self, identity_id: str, session_id: str, draft_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            return confirm_draft(
                db, identity_id, draft_id, identity_id, session_id=session_id
            )

    def cancel(self, identity_id: str, session_id: str, draft_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            return cancel_draft(db, identity_id, draft_id, session_id=session_id)
