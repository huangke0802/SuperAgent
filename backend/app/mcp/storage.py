"""Synchronous storage for grants, drafts, audit records and skills.

Credentials are hashed before they reach this module's insert path; the only
plaintext token exists for the lifetime of one CLI run, in that run's env.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Sequence

from sqlalchemy import select, update

from ..chat.storage import iso
from ..db.ids import new_id
from ..db.models import (
    ChatSession,
    McpAuditLog,
    McpRunGrant,
    Skill,
    Task,
    TaskDraftRecord,
    utc_now,
)
from ..tasks.storage import TaskDraft
from .errors import DraftError

GRANT_TOKEN_BYTES = 32


@dataclass(frozen=True)
class GrantContext:
    """The verified identity and tool scope of one MCP request."""

    id: str
    identity_id: str
    agent_id: str
    session_id: str
    chat_run_id: str
    allowed_tools: tuple[str, ...]
    draft_id: str | None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_grant_token() -> str:
    return secrets.token_urlsafe(GRANT_TOKEN_BYTES)


def issue_grant(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    agent_id: str,
    session_id: str,
    chat_run_id: str,
    allowed_tools: Sequence[str],
    draft_id: str | None,
    ttl_seconds: float,
    now: datetime | None = None,
) -> tuple[str, GrantContext]:
    """Insert one hashed grant. The plaintext is returned only to the caller."""
    now = now or utc_now()
    token = new_grant_token()
    grant_id = new_id()
    ctx = GrantContext(
        id=grant_id,
        identity_id=identity_id,
        agent_id=agent_id,
        session_id=session_id,
        chat_run_id=chat_run_id,
        allowed_tools=tuple(dict.fromkeys(allowed_tools)),
        draft_id=draft_id,
    )
    db.add(
        McpRunGrant(
            id=grant_id,
            token_hash=hash_token(token),
            identity_id=ctx.identity_id,
            agent_id=ctx.agent_id,
            session_id=ctx.session_id,
            chat_run_id=ctx.chat_run_id,
            allowed_tools=list(ctx.allowed_tools),
            draft_id=ctx.draft_id,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            revoked_at=None,
        )
    )
    db.flush()
    return token, ctx


def resolve_grant(db, token: str, now: datetime | None = None) -> GrantContext | None:  # noqa: ANN001
    """A grant is usable only before expiry and before revocation."""
    now = now or utc_now()
    if not token or len(token) > 512:
        return None
    row = db.scalar(
        select(McpRunGrant).where(McpRunGrant.token_hash == hash_token(token))
    )
    if (
        row is None
        or row.revoked_at is not None
        or row.expires_at <= now
    ):
        return None
    return GrantContext(
        id=row.id,
        identity_id=row.identity_id,
        agent_id=row.agent_id,
        session_id=row.session_id,
        chat_run_id=row.chat_run_id,
        allowed_tools=tuple(row.allowed_tools or ()),
        draft_id=row.draft_id,
    )


def bind_grant_run(db, grant_id: str, chat_run_id: str) -> None:  # noqa: ANN001
    """Bind a grant issued before the run row existed to the committed run id."""
    db.execute(
        update(McpRunGrant).where(McpRunGrant.id == grant_id).values(chat_run_id=chat_run_id)
    )


def revoke_grant(db, token: str, now: datetime | None = None) -> bool:  # noqa: ANN001
    now = now or utc_now()
    changed = db.execute(
        update(McpRunGrant)
        .where(McpRunGrant.token_hash == hash_token(token), McpRunGrant.revoked_at.is_(None))
        .values(revoked_at=now)
    ).rowcount
    return changed == 1


def revoke_run(db, chat_run_id: str, now: datetime | None = None) -> int:  # noqa: ANN001
    now = now or utc_now()
    return int(
        db.execute(
            update(McpRunGrant)
            .where(
                McpRunGrant.chat_run_id == chat_run_id,
                McpRunGrant.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        ).rowcount
    )


def revoke_all_active(db, now: datetime | None = None) -> int:  # noqa: ANN001
    """After a restart nothing issued by the old process is trusted."""
    now = now or utc_now()
    return int(
        db.execute(
            update(McpRunGrant)
            .where(McpRunGrant.revoked_at.is_(None))
            .values(revoked_at=now)
        ).rowcount
    )


def add_audit(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    tool_name: str,
    result_category: str,
    chat_run_id: str | None = None,
    draft_id: str | None = None,
    task_id: str | None = None,
    now: datetime | None = None,
) -> None:
    """Only identifiers and a code-like category; never arguments or output."""
    db.add(
        McpAuditLog(
            id=new_id(),
            identity_id=identity_id[:64],
            tool_name=tool_name[:64],
            chat_run_id=chat_run_id,
            draft_id=draft_id,
            task_id=task_id,
            result_category=result_category[:32],
            created_at=now or utc_now(),
        )
    )


# ----- task drafts -------------------------------------------------------


def draft_hash(draft: TaskDraft) -> str:
    """Stable hash of the validated draft. Recomputed only from stored values."""
    canonical = json.dumps(
        {
            "title": draft.title,
            "goal": draft.goal,
            "acceptance_criteria": list(draft.acceptance_criteria),
            "input_template_id": draft.input_template_id,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_draft(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    agent_id: str,
    session_id: str,
    source_chat_run_id: str,
    draft: TaskDraft,
    ttl_seconds: float,
    now: datetime | None = None,
) -> TaskDraftRecord:
    now = now or utc_now()
    row = TaskDraftRecord(
        id=new_id(),
        identity_id=identity_id,
        agent_id=agent_id,
        session_id=session_id,
        source_chat_run_id=source_chat_run_id,
        consuming_chat_run_id=None,
        title=draft.title,
        goal=draft.goal,
        acceptance_criteria=list(draft.acceptance_criteria),
        input_template_id=draft.input_template_id,
        status="pending",
        task_id=None,
        content_hash=draft_hash(draft),
        confirmed_by=None,
        confirmed_at=None,
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(seconds=ttl_seconds),
    )
    db.add(row)
    db.flush()
    return row


def get_draft(
    db,  # noqa: ANN001
    identity_id: str,
    draft_id: str,
    session_id: str | None = None,
    *,
    for_update: bool = False,
) -> TaskDraftRecord:
    statement = select(TaskDraftRecord).where(
        TaskDraftRecord.id == draft_id, TaskDraftRecord.identity_id == identity_id
    )
    if session_id is not None:
        statement = statement.where(TaskDraftRecord.session_id == session_id)
    if for_update:
        statement = statement.with_for_update()
    row = db.scalar(statement)
    if row is None:
        raise DraftError(404, "DRAFT_NOT_FOUND", "任务草案不存在")
    return row


def effective_status(row: TaskDraftRecord, now: datetime | None = None) -> str:
    now = now or utc_now()
    if row.status in {"pending", "confirmed"} and row.expires_at <= now:
        return "expired"
    return row.status


def draft_payload(row: TaskDraftRecord, now: datetime | None = None) -> dict[str, Any]:
    return {
        "draft_id": row.id,
        "title": row.title,
        "goal": row.goal,
        "acceptance_criteria": list(row.acceptance_criteria or []),
        "input_template_id": row.input_template_id,
        "status": effective_status(row, now),
        "expires_at": iso(row.expires_at),
        "task_id": row.task_id,
    }


def list_drafts(
    db,  # noqa: ANN001
    identity_id: str,
    session_id: str,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(TaskDraftRecord)
        .where(
            TaskDraftRecord.identity_id == identity_id,
            TaskDraftRecord.session_id == session_id,
        )
        .order_by(TaskDraftRecord.created_at.desc(), TaskDraftRecord.id.desc())
    ).all()
    return [draft_payload(row, now) for row in rows]


def _draft_state_error(row: TaskDraftRecord, now: datetime) -> DraftError:
    """Consumed is checked before expiry: a finished draft keeps its task id."""
    if row.status == "consumed":
        return DraftError(409, "draft_consumed", "草案已被使用")
    if row.status in {"pending", "confirmed"} and row.expires_at <= now:
        return DraftError(409, "draft_expired", "草案已过期")
    if row.status != "confirmed":
        return DraftError(409, "draft_not_ready", "草案尚未确认")
    return None


def confirm_draft(
    db,  # noqa: ANN001
    identity_id: str,
    draft_id: str,
    confirmed_by: str,
    now: datetime | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    row = get_draft(db, identity_id, draft_id, session_id=session_id)
    if row.status == "consumed":
        raise DraftError(409, "draft_consumed", "草案已被使用")
    if row.status == "confirmed":
        # Idempotent: never rewrite the draft body or its deadline.
        return draft_payload(row, now)
    if row.status == "cancelled" or row.expires_at <= now:
        code = "draft_expired" if row.expires_at <= now else "draft_not_ready"
        raise DraftError(409, code, "草案已过期" if code == "draft_expired" else "草案不可确认")
    changed = db.execute(
        update(TaskDraftRecord)
        .where(
            TaskDraftRecord.id == row.id,
            TaskDraftRecord.identity_id == identity_id,
            TaskDraftRecord.status == "pending",
            TaskDraftRecord.expires_at > now,
        )
        .values(
            status="confirmed",
            confirmed_by=confirmed_by[:64],
            confirmed_at=now,
            updated_at=now,
        )
    ).rowcount
    if changed != 1:
        # A concurrent confirm or cancel won; report the committed state.
        db.refresh(row)
        if row.status == "confirmed":
            return draft_payload(row, now)
        raise _draft_state_error(row, now)
    db.flush()
    return {
        "draft_id": row.id,
        "status": "confirmed",
        "confirmed_at": iso(now),
        "expires_at": iso(row.expires_at),
        "task_id": None,
    }


def cancel_draft(
    db,  # noqa: ANN001
    identity_id: str,
    draft_id: str,
    now: datetime | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    row = get_draft(db, identity_id, draft_id, session_id=session_id)
    if row.status == "consumed":
        raise DraftError(409, "draft_consumed", "草案已被使用")
    if row.status == "cancelled":
        return draft_payload(row, now)
    db.execute(
        update(TaskDraftRecord)
        .where(
            TaskDraftRecord.id == row.id,
            TaskDraftRecord.identity_id == identity_id,
            TaskDraftRecord.status.in_(("pending", "confirmed")),
        )
        .values(status="cancelled", updated_at=now)
    )
    db.flush()
    return {
        "draft_id": row.id,
        "status": "cancelled",
        "expires_at": iso(row.expires_at),
        "task_id": None,
    }


def consume_draft(
    db,  # noqa: ANN001
    identity_id: str,
    draft_id: str,
    task: Task,
    chat_run_id: str | None,
    now: datetime | None = None,
) -> TaskDraftRecord:
    """The conditional update is the single-winner gate for create_task.

    Inbox drafts pass ``None``: they are consumed by the HTTP confirm endpoint,
    never by a chat run or an MCP grant.
    """
    now = now or utc_now()
    row = get_draft(db, identity_id, draft_id, for_update=True)
    if row.status == "consumed":
        if row.task_id:
            return row
        raise DraftError(409, "draft_consumed", "草案已被使用")
    error = _draft_state_error(row, now)
    if error is not None:
        raise error
    changed = db.execute(
        update(TaskDraftRecord)
        .where(
            TaskDraftRecord.id == row.id,
            TaskDraftRecord.identity_id == identity_id,
            TaskDraftRecord.status == "confirmed",
            TaskDraftRecord.expires_at > now,
            TaskDraftRecord.task_id.is_(None),
        )
        .values(
            status="consumed",
            task_id=task.id,
            consuming_chat_run_id=chat_run_id,
            updated_at=now,
        )
    ).rowcount
    if changed != 1:
        # Another call consumed it in the meantime: its committed task is the answer.
        db.refresh(row)
        if row.status == "consumed" and row.task_id:
            return row
        raise DraftError(409, "draft_consumed", "草案已被使用")
    db.flush()
    return row


# ----- skills ------------------------------------------------------------


def _skill_row(db, identity_id: str, skill_id: str) -> Skill:  # noqa: ANN001
    row = db.scalar(
        select(Skill).where(
            Skill.id == skill_id,
            Skill.identity_id == identity_id,
            Skill.deleted_at.is_(None),
        )
    )
    if row is None:
        raise DraftError(404, "SKILL_NOT_FOUND", "技能不存在")
    return row


def skill_payload(row: Skill, *, include_content: bool = True) -> dict[str, Any]:
    data = {
        "skill_id": row.id,
        # Kept for compatibility with earlier internal callers; new clients use skill_id.
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }
    if include_content:
        data["content"] = row.content
    return data


def list_skills(
    db,  # noqa: ANN001
    identity_id: str,
    *,
    include_content: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Skill)
        .where(Skill.identity_id == identity_id, Skill.deleted_at.is_(None))
        .order_by(Skill.created_at.desc(), Skill.id.desc())
        .limit(limit)
    ).all()
    return [skill_payload(row, include_content=include_content) for row in rows]


def get_skill(db, identity_id: str, skill_id: str) -> dict[str, Any]:  # noqa: ANN001
    return skill_payload(_skill_row(db, identity_id, skill_id))


def create_skill(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    actor: str,
    name: str,
    description: str,
    content: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    row = Skill(
        id=new_id(),
        identity_id=identity_id,
        name=name,
        description=description,
        content=content,
        created_by=actor[:64],
        updated_by=actor[:64],
        created_at=now,
        updated_at=now,
        deleted_at=None,
    )
    db.add(row)
    db.flush()
    return skill_payload(row)


def update_skill(
    db,  # noqa: ANN001
    *,
    identity_id: str,
    actor: str,
    skill_id: str,
    changes: dict[str, str],
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    row = _skill_row(db, identity_id, skill_id)
    for key, value in changes.items():
        setattr(row, key, value)
    row.updated_by = actor[:64]
    row.updated_at = now
    db.flush()
    return skill_payload(row)


def delete_skill(
    db,  # noqa: ANN001
    identity_id: str,
    skill_id: str,
    actor: str,
    now: datetime | None = None,
) -> bool:
    """Soft delete. The first delete wins; a repeat is reported explicitly."""
    now = now or utc_now()
    row = db.scalar(
        select(Skill).where(Skill.id == skill_id, Skill.identity_id == identity_id)
    )
    if row is None:
        raise DraftError(404, "SKILL_NOT_FOUND", "技能不存在")
    if row.deleted_at is not None:
        return False
    row.deleted_at = now
    row.updated_by = actor[:64]
    row.updated_at = now
    db.flush()
    return True
