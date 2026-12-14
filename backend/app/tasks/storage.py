"""Synchronous MySQL access for tasks.

Every function here runs inside one short transaction on a worker thread. No
connection or row lock is held while a CLI is running. Final states are written
once and conditionally: a row that already ended is never overwritten.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update

from ..chat.storage import iso, safe_category, safe_message
from ..chat.usage import UsageTotal
from ..db.ids import new_id
from ..db.models import (
    ChatSession,
    Task,
    TaskArtifact,
    TaskEvent,
    TaskRun,
    TaskUsage,
)
from .errors import TaskError

TERMINAL_STATUSES = ("succeeded", "failed", "cancelled", "interrupted")
RUN_ACTIVE_STATUSES = ("running", "stopping")
REVIEW_STATUSES = ("accepted", "changes_requested")

# Safe text per error category. Raw exception and CLI messages can contain host
# paths or secrets and are never stored for display.
MESSAGES = {
    "cleanup_unconfirmed": "运行资源未能确认已清理，请检查旧进程或容器",
    "final_state_unconfirmed": "最终状态未能保存，数据库恢复后记为中断",
    "handle_lost": "运行句柄丢失，请检查旧进程或容器",
    "handle_unavailable": "受控启动期限内未拿到运行句柄，请检查旧进程或容器",
    "no_recent_output": "超过 {seconds} 秒没有新的运行事件（已静默 {idle} 秒），先提醒，不停止",
    "output_save_limit": "输出超过保存上限，后续输出未保存",
    "save_failed": "运行记录保存失败，已停止运行",
    "service_interrupted": "服务重启，运行被中断；请检查旧进程和可能已完成的外部操作",
    "stop_unconfirmed": "停止请求未能确认，请检查旧进程或容器",
    "template_invalid": "输入模板无法使用",
    "template_too_large": "输入模板超过大小上限",
    "timed_out": "任务运行超时，已请求停止",
    "user_cancelled": "员工取消了任务",
    "worker_error": "执行器内部错误",
}


def error_of(code: str | None, message: str | None = None) -> dict[str, Any] | None:
    """A safe, code-like error for display."""
    if not code:
        return None
    known = code if code in MESSAGES else safe_category(code)
    return {"code": known, "message": message or MESSAGES.get(known) or safe_message(known)}


# ----- creation and reads ----------------------------------------------


@dataclass(frozen=True)
class TaskDraft:
    """A validated create request. Nothing else from the request is kept."""

    title: str
    goal: str
    acceptance_criteria: tuple[str, ...]
    source_session_id: str | None = None
    input_template_id: str | None = None
    parent_task_id: str | None = None


def title_from_goal(goal: str, limit: int) -> str:
    for line in goal.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:limit]
    return "未命名任务"


def create_task(db, identity_id: str, draft: TaskDraft, now: datetime) -> Task:  # noqa: ANN001
    task = Task(
        id=new_id(),
        identity_id=identity_id,
        title=draft.title,
        goal=draft.goal,
        acceptance_criteria=list(draft.acceptance_criteria),
        source_session_id=draft.source_session_id,
        input_template_id=draft.input_template_id,
        parent_task_id=draft.parent_task_id,
        status="queued",
        stop_requested=False,
        timeout_requested=False,
        review_status="pending",
        created_at=now,
        updated_at=now,
    )
    db.add(task)
    db.flush()
    return task


def session_exists(db, identity_id: str, session_id: str) -> bool:  # noqa: ANN001
    return (
        db.scalar(
            select(ChatSession.id).where(
                ChatSession.id == session_id, ChatSession.identity_id == identity_id
            )
        )
        is not None
    )


def parent_state(db, identity_id: str, parent_id: str) -> str:  # noqa: ANN001
    """`ok` when the parent task ended and its cleanup was confirmed."""
    task = db.scalar(select(Task).where(Task.id == parent_id, Task.identity_id == identity_id))
    if task is None:
        raise TaskError(404, "TASK_NOT_FOUND", "任务不存在")
    run = run_of_task(db, task.id)
    ended = task.status in TERMINAL_STATUSES and (run is None or run.cleanup_confirmed)
    return "ok" if ended else "unfinished"


def list_tasks(db, identity_id: str, limit: int = 200) -> Sequence[Task]:  # noqa: ANN001
    """Newest first; the order by created time and ID is stable."""
    return db.scalars(
        select(Task)
        .where(Task.identity_id == identity_id)
        .order_by(Task.created_at.desc(), Task.id.desc())
        .limit(limit)
    ).all()


def get_task(db, identity_id: str, task_id: str) -> Task:  # noqa: ANN001
    task = db.scalar(select(Task).where(Task.id == task_id, Task.identity_id == identity_id))
    if task is None:
        # Not found and not yours look the same on purpose.
        raise TaskError(404, "TASK_NOT_FOUND", "任务不存在")
    return task


def run_of_task(db, task_id: str) -> TaskRun | None:  # noqa: ANN001
    return db.scalar(select(TaskRun).where(TaskRun.task_id == task_id))


def task_payload(task: Task) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "title": task.title,
        "goal": task.goal,
        "acceptance_criteria": list(task.acceptance_criteria or []),
        "source_session_id": task.source_session_id,
        "status": task.status,
        "stop_requested": task.stop_requested,
        "created_at": iso(task.created_at),
        "updated_at": iso(task.updated_at),
        "input_template_id": task.input_template_id,
        "parent_task_id": task.parent_task_id,
        "review_status": task.review_status,
        "reviewer": task.reviewer,
        "reviewed_at": iso(task.reviewed_at),
        "review_comment": task.review_comment,
    }


def list_item(task: Task) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "title": task.title,
        "status": task.status,
        "stop_requested": task.stop_requested,
        "created_at": iso(task.created_at),
        "updated_at": iso(task.updated_at),
    }


def usage_payload(usage: TaskUsage | None) -> dict[str, Any] | None:
    if usage is None:
        return None
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        "cache_creation_tokens": None,
        "source": usage.source,
        "cost": None if usage.cost is None else float(usage.cost),
        "currency": usage.currency,
        "cost_source": usage.cost_source,
        "aggregation": usage.aggregation,
        "estimated": usage.is_estimated,
        "price_source": usage.price_source,
        "price_version": usage.price_version,
    }


def event_payload(event: TaskEvent) -> dict[str, Any]:
    return {
        "sequence": event.sequence,
        "type": event.type,
        "category": event.category,
        "content": event.content,
        "created_at": iso(event.created_at),
        "truncated": event.truncated,
    }


def run_payload(db, run: TaskRun) -> dict[str, Any]:  # noqa: ANN001
    warnings = db.scalars(
        select(TaskEvent)
        .where(TaskEvent.task_run_id == run.id, TaskEvent.type == "warning")
        .order_by(TaskEvent.sequence)
    ).all()
    return {
        "run_id": run.id,
        "status": run.status,
        "cli": run.cli,
        "model": run.model,
        "environment": run.environment,
        # `running` means claimed; `started` means the CLI was launched.
        "started": run.started_at is not None,
        "started_at": iso(run.started_at),
        "finished_at": iso(run.finished_at),
        "result": run.result,
        "truncated": run.truncated,
        "error": error_of(run.error_category, run.error_message),
        "usage": usage_payload(db.get(TaskUsage, run.id)),
        "warnings": [event_payload(item) for item in warnings],
    }


# ----- claiming ---------------------------------------------------------


def claim_task(
    db,
    worker_id: str,
    now: datetime,
    snapshot: dict[str, Any],
    workspace_ref: str,
    cli: str,
    model: str | None,
    environment: str,
    task_id: str | None = None,  # noqa: ANN001
) -> tuple[str, str, str | None] | None:
    """Claim the oldest queued task (or one specific task), or return None.

    The conditional UPDATE is the whole claim: 1 row means this Worker got it and
    creates the task's only TaskRun; 0 rows means someone else did (a cancel,
    for instance) and nothing is created.
    """
    statement = select(Task.id).where(Task.status == "queued")
    if task_id is not None:
        statement = statement.where(Task.id == task_id)
    candidates = db.scalars(
        statement.order_by(Task.created_at, Task.id).limit(5 if task_id is None else 1)
    ).all()
    for task_id in candidates:
        changed = db.execute(
            update(Task)
            .where(Task.id == task_id, Task.status == "queued")
            .values(status="running", claimed_by=worker_id, claimed_at=now, updated_at=now)
        ).rowcount
        if changed != 1:
            continue
        task = db.get(Task, task_id)
        run = TaskRun(
            id=new_id(),
            task_id=task_id,
            cli=cli,
            model=model,
            environment=environment,
            workspace_ref=workspace_ref.format(task_id=task_id),
            config_snapshot={
                **snapshot,
                "input_template_id": task.input_template_id,
                # The granted connector scope is filled in when the run is
                # prepared; it is not known at claim time.
                "connectors": [],
            },
            status="running",
            created_at=now,
        )
        db.add(run)
        db.flush()
        return task_id, run.id, task.input_template_id
    return None


def attach_runtime_run(db, run_id: str, runtime_run_id: str, resource_ref: str | None, now: datetime) -> None:  # noqa: ANN001
    """Save the Runtime ID once the handle exists. Never before: there is nothing to save."""
    run = db.get(TaskRun, run_id)
    if run is None or run.status not in RUN_ACTIVE_STATUSES:
        return
    run.runtime_run_id = runtime_run_id
    if resource_ref:
        run.resource_ref = resource_ref


def save_connector_scope(
    db, run_id: str, scope: list[dict[str, Any]]  # noqa: ANN001
) -> None:
    """Record the external connectors this run was granted.

    Only identifiers, versions and the tool scope are stored. No credential
    ever reaches this column.
    """
    run = db.get(TaskRun, run_id)
    if run is None:
        return
    snapshot = dict(run.config_snapshot or {})
    snapshot["connectors"] = scope
    run.config_snapshot = snapshot


# ----- events -----------------------------------------------------------


@dataclass(frozen=True)
class EventDraft:
    type: str  # started | output | warning | error | finished
    content: str = ""
    category: str | None = None
    truncated: bool = False


def _next_sequence(db, run_id: str) -> int:  # noqa: ANN001
    last = db.scalar(select(func.max(TaskEvent.sequence)).where(TaskEvent.task_run_id == run_id))
    return int(last or 0) + 1


def save_events(
    db,
    run_id: str,
    drafts: Sequence[EventDraft],
    at: datetime,
    *,
    activity_at: datetime | None = None,
    started_at: datetime | None = None,
    truncated: bool = False,  # noqa: ANN001
) -> int:
    """Append events to a run that is still active. Returns how many were saved.

    The run row is locked for the whole call, so the Worker and the Watchdog
    never allocate the same sequence; the unique constraint is the last guard.
    """
    run = db.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
    if run is None or run.status not in RUN_ACTIVE_STATUSES:
        return 0
    sequence = _next_sequence(db, run_id)
    for draft in drafts:
        db.add(
            TaskEvent(
                task_run_id=run_id,
                sequence=sequence,
                type=draft.type,
                category=draft.category,
                content=draft.content,
                truncated=draft.truncated,
                created_at=at,
            )
        )
        sequence += 1
    # Only a new Runtime event moves the activity clock.
    if activity_at is not None:
        run.last_activity_at = activity_at
    if started_at is not None:
        run.started_at = started_at
    if truncated:
        run.truncated = True
    db.flush()
    return len(drafts)


def events_page(db, task_id: str, after: int, limit: int) -> tuple[list[dict[str, Any]], int | None]:  # noqa: ANN001
    run = run_of_task(db, task_id)
    if run is None:
        return [], None
    rows = db.scalars(
        select(TaskEvent)
        .where(TaskEvent.task_run_id == run.id, TaskEvent.sequence > after)
        .order_by(TaskEvent.sequence)
        .limit(limit + 1)
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return [event_payload(row) for row in rows], (rows[-1].sequence if more else None)


# ----- stopping ---------------------------------------------------------


def request_cancel(db, identity_id: str, task_id: str, now: datetime) -> dict[str, Any]:  # noqa: ANN001
    """Register the stop. A queued task ends here; a running one is stopped by its Worker."""
    task = db.scalar(
        select(Task).where(Task.id == task_id, Task.identity_id == identity_id).with_for_update()
    )
    if task is None:
        raise TaskError(404, "TASK_NOT_FOUND", "任务不存在")
    if task.status in TERMINAL_STATUSES:
        return {
            "task_id": task.id,
            "accepted": False,
            "status": task.status,
            "stop_requested": task.stop_requested,
        }
    # The first reason registered is the one kept.
    task.stop_reason = task.stop_reason or "user_cancelled"
    task.stop_requested = True
    task.stop_requested_at = task.stop_requested_at or now
    task.updated_at = now
    if task.status == "queued":
        # Nothing is running: the cancel takes effect at once, and no claim can win.
        task.status = "cancelled"
        task.finished_at = now
    else:
        run = run_of_task(db, task.id)
        if run is not None and run.status == "running":
            run.status = "stopping"
    db.flush()
    return {
        "task_id": task.id,
        "accepted": True,
        "status": task.status,
        "stop_requested": True,
    }


def request_timeout(db, task_id: str, now: datetime) -> bool:
    """The Watchdog reached the total limit. One effective stop request per task."""
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if task is None or task.status != "running" or task.timeout_requested:
        return False
    task.timeout_requested = True
    task.stop_reason = task.stop_reason or "timeout"
    task.stop_requested = True
    task.stop_requested_at = task.stop_requested_at or now
    task.updated_at = now
    run = run_of_task(db, task.id)
    if run is not None and run.status == "running":
        run.status = "stopping"
    return True


def warn_stall(db, task_id: str, now: datetime, idle_seconds: int, stall_seconds: int) -> int:  # noqa: ANN001
    """One `no_recent_output` reminder per silent stretch. Never touches the activity clock."""
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if task is None or task.status != "running":
        return 0
    run = run_of_task(db, task_id)
    if run is None:
        return 0
    run = db.scalar(select(TaskRun).where(TaskRun.id == run.id).with_for_update())
    if run.status not in RUN_ACTIVE_STATUSES:
        return 0
    activity = run.last_activity_at or run.created_at
    # A reminder already exists for this silent stretch.
    if run.stall_warned_at is not None and run.stall_warned_at >= activity:
        return 0
    content = MESSAGES["no_recent_output"].format(seconds=stall_seconds, idle=idle_seconds)
    saved = save_events(
        db, run.id, [EventDraft("warning", content, "no_recent_output")], now
    )
    if saved:
        run.stall_warned_at = now
    return saved


def running_rows(db) -> list[dict[str, Any]]:  # noqa: ANN001
    rows = db.execute(
        select(
            Task.id.label("task_id"),
            Task.timeout_requested,
            Task.stop_requested,
            Task.stop_requested_at,
            TaskRun.id.label("run_id"),
            TaskRun.status.label("run_status"),
            TaskRun.created_at.label("run_created_at"),
            TaskRun.last_activity_at,
            TaskRun.resource_ref,
        )
        .join(TaskRun, TaskRun.task_id == Task.id)
        .where(Task.status == "running")
    ).all()
    return [dict(row._mapping) for row in rows]


# ----- finishing --------------------------------------------------------


@dataclass(frozen=True)
class ArtifactDraft:
    """One delivered file, already copied into controlled storage."""

    name: str
    type: str
    size_bytes: int
    sha256: str | None
    storage_path: str


@dataclass(frozen=True)
class RunFinish:
    """What the Worker writes when its run has ended.

    The final status is decided here, inside the final transaction and with the
    task row locked, from the Runtime's status, the stop reason registered first
    and whether the exit was confirmed.
    """

    task_id: str
    run_id: str
    # succeeded | failed | cancelled | timed_out, as the Runtime reported it.
    runtime_status: str
    error_category: str | None
    result: str | None
    truncated: bool
    started_at: datetime | None
    finished_at: datetime
    cleanup_confirmed: bool
    resource_ref: str | None
    runtime_run_id: str | None
    cli_session_ref: str | None
    usage: UsageTotal | None
    artifacts: tuple[ArtifactDraft, ...] = ()
    # (category, text) saved as `warning` events before the `finished` event.
    warnings: tuple[tuple[str, str], ...] = ()


SUMMARIES = {
    "succeeded": "运行成功结束；执行完成，待查看结果",
    "failed": "运行失败",
    "cancelled": "停止已确认，任务已取消",
    "interrupted": "运行中断，请检查旧进程或容器和可能已完成的外部操作",
}


def decide(
    runtime_status: str, stop_reason: str | None, error_category: str | None, confirmed: bool
) -> tuple[str, str | None]:
    """(task status, error code) of one ended run.

    - An exit nobody confirmed is `interrupted`, whatever else happened.
    - A run that ended normally stays `succeeded`; a cancel arriving later
      changes nothing.
    - The stop reason registered first wins: a stop the Watchdog asked for is
      `failed / timed_out`, never a cancel by the employee.
    """
    if not confirmed:
        return "interrupted", error_category or "cleanup_unconfirmed"
    if runtime_status == "succeeded":
        return "succeeded", None
    if stop_reason == "timeout" or runtime_status == "timed_out":
        return "failed", "timed_out"
    if stop_reason == "user_cancelled" or runtime_status == "cancelled":
        return "cancelled", None
    return "failed", error_category or "cli_error"


def save_usage(db, run: TaskRun, usage: UsageTotal) -> None:  # noqa: ANN001
    db.add(
        TaskUsage(
            run_id=run.id,
            cli=run.cli,
            model=run.model,
            aggregation=usage.aggregation,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            source=usage.source,
            cost=usage.cost,
            currency=usage.currency,
            cost_source=usage.cost_source,
            is_estimated=usage.is_estimated,
            price_source=usage.price_source,
            price_version=usage.price_version,
        )
    )


def _final_event(db, run: TaskRun, at: datetime, summary: str) -> None:  # noqa: ANN001
    db.add(
        TaskEvent(
            task_run_id=run.id,
            sequence=_next_sequence(db, run.id),
            type="finished",
            content=summary,
            created_at=at,
        )
    )


def finish_run(db, finish: RunFinish, now: datetime) -> str | None:  # noqa: ANN001
    """Write the final state of a run and its task exactly once.

    Returns the status written, or None when the run had already ended: a late
    writer never overwrites a final state.
    """
    task = db.scalar(select(Task).where(Task.id == finish.task_id).with_for_update())
    run = db.scalar(select(TaskRun).where(TaskRun.id == finish.run_id).with_for_update())
    if task is None or run is None:
        raise LookupError("task or run does not exist")
    if run.status not in RUN_ACTIVE_STATUSES or task.status != "running":
        return None
    status, code = decide(
        finish.runtime_status, task.stop_reason, finish.error_category, finish.cleanup_confirmed
    )
    error = error_of(code)
    run.status = status
    run.result = finish.result
    run.truncated = finish.truncated
    run.error_category = error["code"] if error else None
    run.error_message = error["message"] if error else None
    run.finished_at = finish.finished_at
    run.cleanup_confirmed = finish.cleanup_confirmed
    if finish.started_at is not None:
        run.started_at = finish.started_at
    if finish.resource_ref:
        run.resource_ref = finish.resource_ref
    if finish.runtime_run_id:
        run.runtime_run_id = finish.runtime_run_id
    run.cli_session_ref = finish.cli_session_ref
    if finish.usage is not None:
        save_usage(db, run, finish.usage)
    for draft in finish.artifacts:
        db.add(
            TaskArtifact(
                id=new_id(),
                task_run_id=run.id,
                name=draft.name,
                type=draft.type,
                storage_path=draft.storage_path,
                size_bytes=draft.size_bytes,
                sha256=draft.sha256,
                created_at=now,
            )
        )
    task.status = status
    task.updated_at = now
    task.finished_at = finish.finished_at
    db.flush()
    for category, text in finish.warnings:
        db.add(
            TaskEvent(
                task_run_id=run.id,
                sequence=_next_sequence(db, run.id),
                type="warning",
                category=category,
                content=text,
                created_at=now,
            )
        )
        db.flush()
    summary = SUMMARIES[status] + (f"：{error['message']}" if error else "")
    _final_event(db, run, now, summary)
    db.flush()
    return status


def interrupt_run(
    db,
    task_id: str,
    run_id: str,
    code: str,
    now: datetime,
    *,
    cleanup_confirmed: bool = False,
    resource_ref: str | None = None,  # noqa: ANN001
) -> bool:
    """End a run this process cannot confirm. Nothing here claims the resource is gone."""
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    run = db.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
    if task is None or run is None or run.status not in RUN_ACTIVE_STATUSES:
        return False
    error = error_of(code)
    run.status = "interrupted"
    run.error_category = error["code"] if error else None
    run.error_message = error["message"] if error else None
    run.finished_at = now
    run.cleanup_confirmed = cleanup_confirmed
    if resource_ref:
        run.resource_ref = resource_ref
    task.status = "interrupted"
    task.updated_at = now
    task.finished_at = now
    db.flush()
    _final_event(db, run, now, error["message"] if error else "运行中断")
    return True


def mark_interrupted(db, now: datetime) -> dict[str, int]:  # noqa: ANN001
    """After a restart: whatever was in flight is interrupted, never re-run."""
    error = error_of("service_interrupted") or {}
    tasks = db.scalars(select(Task).where(Task.status == "running")).all()
    runs = db.scalars(
        select(TaskRun).where(TaskRun.status.in_(RUN_ACTIVE_STATUSES))
    ).all()
    for task in tasks:
        task.status = "interrupted"
        task.updated_at = now
        task.finished_at = now
    for run in runs:
        run.status = "interrupted"
        run.error_category = error["code"]
        run.error_message = error["message"]
        run.finished_at = now
    return {"tasks": len(tasks), "runs": len(runs)}


def artifacts_of(db, task_id: str) -> Sequence[TaskArtifact]:  # noqa: ANN001
    run = run_of_task(db, task_id)
    if run is None:
        return []
    return db.scalars(
        select(TaskArtifact)
        .where(TaskArtifact.task_run_id == run.id)
        .order_by(TaskArtifact.created_at, TaskArtifact.id)
    ).all()


def artifact_download_url(task_id: str, artifact_id: str) -> str:
    return f"/api/v1/tasks/{task_id}/artifacts/{artifact_id}/content"


def artifact_payload(artifact: TaskArtifact, task_id: str) -> dict[str, Any]:  # noqa: ANN001
    return {
        "artifact_id": artifact.id,
        "run_id": artifact.task_run_id,
        "name": artifact.name,
        "type": artifact.type,
        "size": artifact.size_bytes,
        "created_at": iso(artifact.created_at),
        "download_url": artifact_download_url(task_id, artifact.id),
    }


def artifact_row(db, task_id: str, artifact_id: str) -> TaskArtifact | None:  # noqa: ANN001
    run = run_of_task(db, task_id)
    if run is None:
        return None
    return db.scalar(
        select(TaskArtifact).where(
            TaskArtifact.id == artifact_id, TaskArtifact.task_run_id == run.id
        )
    )


def review_task(
    db,
    identity_id: str,
    task_id: str,
    status: str,
    comment: str | None,
    now: datetime,  # noqa: ANN001
) -> tuple[Task, bool]:
    """Record the review. Returns the task and whether anything changed."""
    task = db.scalar(
        select(Task).where(Task.id == task_id, Task.identity_id == identity_id).with_for_update()
    )
    if task is None:
        raise TaskError(404, "TASK_NOT_FOUND", "任务不存在")
    run = run_of_task(db, task.id)
    if (
        task.status not in TERMINAL_STATUSES
        or run is None
        or not run.cleanup_confirmed
    ):
        raise TaskError(
            409, "REVIEW_NOT_ALLOWED", "运行结束且清理确认后才能审阅"
        )
    if task.review_status == status:
        # The same conclusion again changes nothing.
        return task, False
    task.review_status = status
    task.reviewer = identity_id
    task.reviewed_at = now
    task.review_comment = comment
    task.updated_at = now
    db.flush()
    return task, True


def answer_confirmation_in(
    db,
    identity_id: str,
    task_id: str,
    request_id: str,
    expected_version: int,
    content_version: int,
    answer: str,
    now: datetime,  # noqa: ANN001
) -> Task | None:
    """Consume one pending clarification in the original Task transaction.

    This is the compatibility point used by Inbox's default-closed advancement
    policy. It does not expose a new HTTP answer API and never changes the run
    result: it only resumes the queued Task after a verified answer. A person
    answering first, a version change or a cancellation makes this update lose.
    """
    task = db.scalar(
        select(Task).where(Task.id == task_id, Task.identity_id == identity_id).with_for_update()
    )
    if task is None:
        return None
    changed = db.execute(
        update(Task)
        .where(
            Task.id == task_id,
            Task.identity_id == identity_id,
            Task.status == "waiting_confirmation",
            Task.confirmation_request_id == request_id,
            Task.confirmation_expected_version == expected_version,
            Task.version == content_version,
            Task.confirmation_answered_at.is_(None),
        )
        .values(
            status="queued",
            version=Task.version + 1,
            confirmation_answered_at=now,
            confirmation_answer=answer,
            updated_at=now,
        )
    ).rowcount
    if changed != 1:
        return None
    db.flush()
    return task
