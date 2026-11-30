"""Synchronous MySQL access for Automation.

Every caller supplies the session and the transaction boundary. A firing writes
its decision, the queued Task and the next run time in one short transaction;
this module never commits on its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select

from ..chat.storage import iso
from ..db.ids import new_id
from ..db.models import Automation, AutomationRun, Task
from .errors import AutomationError

RECENT_RUNS = 5


@dataclass(frozen=True)
class AutomationDraft:
    name: str
    goal: str
    acceptance_criteria: tuple[str, ...]
    input_template_id: str | None
    type: str
    timezone: str
    run_at: datetime | None
    cron: str | None
    next_run_at: datetime | None
    revision: int = 1
    enabled: bool = True


def create_automation(
    db, identity_id: str, draft: AutomationDraft, now: datetime  # noqa: ANN001
) -> Automation:
    row = Automation(
        id=new_id(),
        identity_id=identity_id,
        name=draft.name,
        goal=draft.goal,
        acceptance_criteria=list(draft.acceptance_criteria),
        input_template_id=draft.input_template_id,
        revision=draft.revision,
        type=draft.type,
        timezone=draft.timezone,
        run_at=draft.run_at,
        cron=draft.cron,
        enabled=draft.enabled,
        next_run_at=draft.next_run_at,
        overlap_policy="skip",
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def get_automation(
    db, identity_id: str, automation_id: str, *, for_update: bool = False  # noqa: ANN001
) -> Automation:
    query = select(Automation).where(
        Automation.id == automation_id, Automation.identity_id == identity_id
    )
    if for_update:
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None:
        raise AutomationError(404, "AUTOMATION_NOT_FOUND", "自动化计划不存在")
    return row


def list_automations(db, identity_id: str, limit: int = 200) -> Sequence[Automation]:  # noqa: ANN001
    return db.scalars(
        select(Automation)
        .where(Automation.identity_id == identity_id)
        .order_by(Automation.created_at.desc(), Automation.id.desc())
        .limit(limit)
    ).all()


def due_ids(db, now: datetime, limit: int) -> list[str]:  # noqa: ANN001
    rows = db.scalars(
        select(Automation.id)
        .where(
            Automation.enabled.is_(True),
            Automation.next_run_at.is_not(None),
            Automation.next_run_at <= now,
        )
        .order_by(Automation.next_run_at.asc(), Automation.id.asc())
        .limit(limit)
    ).all()
    return list(rows)


def identity_of(db, automation_id: str) -> str | None:  # noqa: ANN001
    """Owner of one plan, used by the scanner to scope a firing."""
    return db.scalar(
        select(Automation.identity_id).where(Automation.id == automation_id)
    )


def run_for_point(db, automation_id: str, scheduled_at: datetime) -> AutomationRun | None:  # noqa: ANN001
    return db.scalar(
        select(AutomationRun).where(
            AutomationRun.automation_id == automation_id,
            AutomationRun.scheduled_at == scheduled_at,
        )
    )


def create_run(
    db,  # noqa: ANN001
    automation: Automation,
    *,
    scheduled_at: datetime,
    fired_at: datetime,
    result: str,
    task_id: str | None,
    reason: str | None,
    now: datetime,
    blocking_run_id: str | None = None,
) -> AutomationRun:
    row = AutomationRun(
        id=new_id(),
        automation_id=automation.id,
        scheduled_at=scheduled_at,
        fired_at=fired_at,
        result=result,
        task_id=task_id,
        blocking_run_id=blocking_run_id,
        reason=reason,
        revision=automation.revision,
        goal=automation.goal,
        acceptance_criteria=list(automation.acceptance_criteria or []),
        input_template_id=automation.input_template_id,
        created_at=now,
    )
    db.add(row)
    db.flush()
    return row


def last_created_run(db, automation_id: str) -> AutomationRun | None:  # noqa: ANN001
    return db.scalar(
        select(AutomationRun)
        .where(
            AutomationRun.automation_id == automation_id,
            AutomationRun.result == "created",
            AutomationRun.task_id.is_not(None),
        )
        .order_by(AutomationRun.scheduled_at.desc(), AutomationRun.id.desc())
        .limit(1)
    )


def task_of(db, identity_id: str, task_id: str) -> Task | None:  # noqa: ANN001
    return db.scalar(select(Task).where(Task.id == task_id, Task.identity_id == identity_id))


def get_run(
    db, automation_id: str, run_id: str, *, for_update: bool = False  # noqa: ANN001
) -> AutomationRun | None:
    query = select(AutomationRun).where(
        AutomationRun.id == run_id, AutomationRun.automation_id == automation_id
    )
    if for_update:
        query = query.with_for_update()
    return db.scalar(query)


def runs_page(
    db, automation_id: str, cursor_run_id: str | None, limit: int  # noqa: ANN001
) -> tuple[list[AutomationRun], str | None]:
    query = select(AutomationRun).where(AutomationRun.automation_id == automation_id)
    if cursor_run_id:
        anchor = get_run(db, automation_id, cursor_run_id)
        if anchor is None:
            raise AutomationError(422, "VALIDATION_ERROR", "分页游标无效", {"errors": [{"loc": ["cursor"], "type": "invalid"}]})
        query = query.where(
            or_(
                AutomationRun.scheduled_at < anchor.scheduled_at,
                and_(
                    AutomationRun.scheduled_at == anchor.scheduled_at,
                    AutomationRun.id < anchor.id,
                ),
            )
        )
    rows = db.scalars(
        query.order_by(AutomationRun.scheduled_at.desc(), AutomationRun.id.desc()).limit(limit + 1)
    ).all()
    items = list(rows[:limit])
    next_cursor = items[-1].id if len(rows) > limit and items else None
    return items, next_cursor


def task_status(db, identity_id: str, task_id: str | None) -> str | None:  # noqa: ANN001
    if not task_id:
        return None
    return db.scalar(select(Task.status).where(Task.id == task_id, Task.identity_id == identity_id))


def list_item(row: Automation) -> dict[str, Any]:
    return {
        "automation_id": row.id,
        "name": row.name,
        "type": row.type,
        "timezone": row.timezone,
        "enabled": row.enabled,
        "next_run_at": iso(row.next_run_at),
        "revision": row.revision,
        "updated_at": iso(row.updated_at),
    }


def automation_payload(row: Automation) -> dict[str, Any]:
    return {
        "automation_id": row.id,
        "name": row.name,
        "goal": row.goal,
        "acceptance_criteria": list(row.acceptance_criteria or []),
        "input_template_id": row.input_template_id,
        "revision": row.revision,
        "type": row.type,
        "timezone": row.timezone,
        "run_at": iso(row.run_at),
        "cron": row.cron,
        "enabled": row.enabled,
        "next_run_at": iso(row.next_run_at),
        "overlap_policy": row.overlap_policy,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }


def run_payload(row: AutomationRun, current_status: str | None = None) -> dict[str, Any]:
    return {
        "run_id": row.id,
        "automation_id": row.automation_id,
        "scheduled_at": iso(row.scheduled_at),
        "fired_at": iso(row.fired_at),
        "result": row.result,
        "task_id": row.task_id,
        "task_status": current_status,
        "blocking_run_id": row.blocking_run_id,
        "reason": row.reason,
        "revision": row.revision,
        "goal": row.goal,
        "acceptance_criteria": list(row.acceptance_criteria or []),
        "input_template_id": row.input_template_id,
        "overlap_resolved_at": iso(row.overlap_resolved_at),
        "resolved_by": row.resolved_by,
        "resolution_note": row.resolution_note,
    }
