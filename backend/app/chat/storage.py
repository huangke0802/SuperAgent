"""Synchronous MySQL access for chat.

Every function here runs inside one short transaction on a worker thread. No
connection or lock is held while the CLI is running.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from ..db.ids import new_id
from ..db.models import (
    ChatMessage,
    ChatRun,
    ChatRunEvent,
    ChatSession,
    ChatUsage,
    utc_now,
)
from .config import ChatConfig
from .errors import ChatError, session_busy
from .usage import UsageTotal

RUNNING_STATUSES = ("pending", "running")

# Safe, user-facing text per error category. Raw exception and CLI messages can
# contain host paths or secrets and are never stored for display.
SAFE_MESSAGES = {
    "adapter_error": "CLI 启动配置无效",
    "cancel_requested": "已停止",
    "capability_unsupported": "当前 CLI 或执行环境不支持该操作",
    "cleanup_unconfirmed": "运行资源清理未确认",
    "cli_error": "CLI 报告执行错误",
    "exit_code": "CLI 异常退出",
    "invalid_config": "运行配置无效",
    "invalid_launch_spec": "CLI 启动参数无效",
    "invalid_request": "运行请求无效",
    "internal_error": "服务内部错误",
    "mock_error": "CLI 报告执行错误",
    "mock_result_error": "CLI 报告执行错误",
    "plugin_unavailable": "CLI 或执行环境不可用",
    "protocol_error": "CLI 输出格式异常",
    "result_error": "CLI 报告执行错误",
    "save_failed": "回复保存失败",
    "service_interrupted": "服务重启，本轮运行被中断",
    "service_interrupted_unconfirmed": "服务重启后无法确认上一轮进程已退出",
    "session_not_found": "CLI 会话无法恢复",
    "start_failed": "CLI 启动失败",
    "submit_failed": "CLI 启动失败",
    "timeout": "运行超时",
}
DEFAULT_SAFE_MESSAGE = "CLI 执行失败"
_BLOCKED_MESSAGES = {
    "cleanup_unconfirmed": "上一轮运行的进程或容器未能确认已停止",
    "service_interrupted_unconfirmed": "服务重启后无法确认上一轮进程已退出",
}


def safe_category(category: str | None) -> str:
    """Keep only code-like categories; anything else collapses to `cli_error`."""
    if (
        category
        and len(category) <= 40
        and category.replace("_", "").isalnum()
        and category == category.lower()
    ):
        return category
    return "cli_error"


def safe_message(category: str | None) -> str:
    return SAFE_MESSAGES.get(safe_category(category), DEFAULT_SAFE_MESSAGE)


def blocked_message(code: str | None) -> str:
    return _BLOCKED_MESSAGES.get(code or "", "会话已被阻止")


def error_payload(code: str | None, message: str | None) -> dict[str, Any] | None:
    if not code:
        return None
    return {"code": code, "message": message or DEFAULT_SAFE_MESSAGE}


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z") + "Z"


def resume_environment_key(adapter: str, environment: str, root: Path) -> str:
    """Identifies the CLI type and launch environment a session reference belongs to."""
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return f"{adapter}:{environment}:{digest}"


def title_from_content(content: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:30]
    return content.strip()[:30]


@dataclass(frozen=True)
class TurnRecord:
    run_id: str
    session_id: str
    user_message_id: str
    assistant_message_id: str
    content: str
    session_ref: str | None
    workspace: Path
    request_id: str | None
    config_snapshot: dict[str, Any]


@dataclass(frozen=True)
class TurnOutcome:
    """What one finished turn writes to the database."""

    run_id: str
    status: str
    text: str | None
    truncated: bool
    error_category: str | None
    error_message: str | None
    session_ref: str | None
    runtime_run_id: str | None
    started_at: datetime | None
    ended_at: datetime
    usage: UsageTotal
    resource_ref: str | None
    block_code: str | None = None


@dataclass(frozen=True)
class TraceRecord:
    """One normalized Runtime event waiting to be written to `chat_run_events`."""

    run_id: str
    sequence: int
    type: str
    created_at: datetime
    stream: str | None = None
    error_category: str | None = None
    final_status: str | None = None
    trace: dict[str, Any] = field(default_factory=dict)


def _session_error(session: ChatSession) -> dict[str, Any] | None:
    if session.status == "blocked":
        return {
            "code": session.blocked_code or "blocked",
            "message": session.blocked_message or "会话已被阻止",
        }
    return None


def session_payload(session: ChatSession, override: str | None = None) -> dict[str, Any]:
    status = override or session.status
    error = _session_error(session)
    if status == "save_failed":
        error = {"code": "save_failed", "message": "上一轮回复保存失败"}
    return {
        "session_id": session.id,
        "title": session.title,
        "status": status,
        "error": error,
        "updated_at": iso(session.updated_at),
        "archived_at": iso(session.archived_at),
    }


def message_payload(message: ChatMessage, usage: ChatUsage | None) -> dict[str, Any]:
    return {
        "message_id": message.id,
        "run_id": message.run_id,
        "role": message.role,
        "content": message.content,
        "status": message.status,
        "truncated": bool(message.truncated),
        "error": error_payload(message.error_code, message.error_message),
        "usage": _usage_payload(usage),
        "created_at": iso(message.created_at),
    }


def _usage_payload(usage: ChatUsage | None) -> dict[str, Any] | None:
    if usage is None:
        return None
    cost = None if usage.cost is None else float(usage.cost)
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        "source": usage.source,
        "cost": cost,
        "currency": usage.currency,
        "cost_source": usage.cost_source,
        "estimated": bool(usage.is_estimated),
        "price_source": usage.price_source,
        "price_version": usage.price_version,
    }


def create_session(db, cfg: ChatConfig) -> ChatSession:  # noqa: ANN001
    now = utc_now()
    # The server-generated id also names the independent workspace directory.
    session_id = new_id()
    session = ChatSession(
        id=session_id,
        identity_id=cfg.identity_id,
        agent_id=cfg.agent_id,
        title=cfg.default_title,
        workspace_ref=f"chat/{session_id}",
        status="idle",
        created_at=now,
        updated_at=now,
    )
    db.add(session)
    db.flush()
    return session


def get_session(db, cfg: ChatConfig, session_id: str) -> ChatSession:  # noqa: ANN001
    session = db.get(ChatSession, session_id)
    # An unknown id, a foreign id and a deleted id look identical to the caller.
    if (
        session is None
        or session.identity_id != cfg.identity_id
        or session.deleted_at is not None
    ):
        raise ChatError(404, "NOT_FOUND", "会话不存在")
    return session


def list_sessions(  # noqa: ANN001
    db, cfg: ChatConfig, include_archived: bool = False
) -> list[ChatSession]:
    statement = select(ChatSession).where(
        ChatSession.identity_id == cfg.identity_id,
        ChatSession.deleted_at.is_(None),
    )
    if include_archived:
        statement = statement.where(ChatSession.archived_at.isnot(None))
    else:
        statement = statement.where(ChatSession.archived_at.is_(None))
    statement = statement.order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
    return list(db.scalars(statement))


def _ensure_mutable(session: ChatSession) -> None:
    if session.status in RUNNING_STATUSES or session.current_run_id is not None:
        raise ChatError(409, "SESSION_RUNNING", "会话正在生成回复，请等待结束或先停止")


def rename_session(  # noqa: ANN001
    db, cfg: ChatConfig, session_id: str, title: str
) -> ChatSession:
    session = get_session(db, cfg, session_id)
    session.title = title
    session.updated_at = utc_now()
    return session


def set_archived(  # noqa: ANN001
    db, cfg: ChatConfig, session_id: str, archived: bool
) -> ChatSession:
    session = get_session(db, cfg, session_id)
    _ensure_mutable(session)
    session.archived_at = utc_now() if archived else None
    session.updated_at = utc_now()
    return session


def soft_delete_session(db, cfg: ChatConfig, session_id: str) -> ChatSession:  # noqa: ANN001
    session = get_session(db, cfg, session_id)
    _ensure_mutable(session)
    session.deleted_at = utc_now()
    session.archived_at = None
    session.updated_at = utc_now()
    return session


def load_messages(  # noqa: ANN001
    db, session_id: str
) -> list[tuple[ChatMessage, ChatUsage | None]]:
    statement = (
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
    )
    messages = list(db.scalars(statement))
    run_ids = [message.run_id for message in messages if message.role == "assistant"]
    usage_by_run: dict[str, ChatUsage] = {}
    if run_ids:
        for usage in db.scalars(select(ChatUsage).where(ChatUsage.run_id.in_(run_ids))):
            usage_by_run[usage.run_id] = usage
    return [
        (message, usage_by_run.get(message.run_id) if message.role == "assistant" else None)
        for message in messages
    ]


def begin_turn(
    db,
    cfg: ChatConfig,
    session_id: str,
    content: str,
    request_id: str | None,
) -> TurnRecord:  # noqa: ANN001
    """Validate and record one send, or raise without leaving anything behind.

    The occupancy check and the inserts share one transaction; the session row
    is locked so two sends cannot both pass the check.
    """
    session = db.get(ChatSession, session_id, with_for_update=True)
    if session is None or session.identity_id != cfg.identity_id:
        raise ChatError(404, "NOT_FOUND", "会话不存在")
    if session.status != "idle" or session.current_run_id is not None:
        raise session_busy(session.status, _session_error(session))

    session_ref = _resume_reference(session, cfg)

    now = utc_now()
    run_id = new_id()
    user_id = new_id()
    assistant_id = new_id()
    snapshot = _config_snapshot(cfg)
    db.add(
        ChatMessage(
            id=user_id,
            session_id=session.id,
            run_id=run_id,
            role="user",
            content=content,
            created_at=now,
        )
    )
    db.add(
        ChatMessage(
            id=assistant_id,
            session_id=session.id,
            run_id=run_id,
            role="assistant",
            content="",
            status="pending",
            created_at=now + timedelta(microseconds=1),
        )
    )
    db.add(
        ChatRun(
            id=run_id,
            session_id=session.id,
            user_message_id=user_id,
            assistant_message_id=assistant_id,
            config_snapshot=snapshot,
            status="pending",
            created_at=now,
            request_id=request_id,
        )
    )
    if session.title == cfg.default_title:
        session.title = title_from_content(content)
    session.status = "running"
    session.current_run_id = run_id
    session.updated_at = now
    db.flush()
    return TurnRecord(
        run_id=run_id,
        session_id=session.id,
        user_message_id=user_id,
        assistant_message_id=assistant_id,
        content=content,
        session_ref=session_ref,
        workspace=cfg.workspace_base / session.id,
        request_id=request_id,
        config_snapshot=snapshot,
    )


def _config_snapshot(cfg: ChatConfig) -> dict[str, Any]:
    return {
        "agent_id": cfg.agent_id,
        "adapter": cfg.adapter,
        "environment": cfg.environment,
        "model_id": cfg.model_id,
        "timeout_seconds": cfg.timeout_seconds,
        "permission_mode": cfg.permission_mode,
        "cli_env_key": cfg.cli_env_key,
    }


def _resume_reference(session: ChatSession, cfg: ChatConfig) -> str | None:
    """Decide whether this turn continues the existing CLI session.

    - No CLI launched yet: start a new CLI session.
    - A CLI was launched: the reference must exist and the environment must still
      support it. Anything else is an explicit error, never a silent new session.
    """
    if session.cli_launch_state != "started":
        return None
    if not cfg.resume_supported:
        raise ChatError(
            409,
            "RESUME_UNSUPPORTED",
            "当前执行环境不支持续聊，请新建聊天",
            {"session_status": session.status},
        )
    if session.cli_env_key != cfg.cli_env_key:
        raise ChatError(
            409,
            "RESUME_ENVIRONMENT_CHANGED",
            "CLI 类型或执行环境已改变，无法续聊，请新建聊天",
            {"session_status": session.status},
        )
    if not session.cli_session_id:
        raise ChatError(
            409,
            "RESUME_REFERENCE_MISSING",
            "上一轮未返回可恢复的 CLI 会话，无法续聊，请新建聊天",
            {"session_status": session.status},
        )
    return session.cli_session_id


def mark_submitted(db, run_id: str, submitted_at: datetime) -> None:  # noqa: ANN001
    """Write-ahead record, made before the run is handed to the Runtime.

    If this cannot be written, the run is not submitted at all. That is what
    lets startup recovery tell "never handed over" from "a CLI may be alive".
    """
    run = db.get(ChatRun, run_id)
    if run is None or run.status != "pending" or run.submitted_at is not None:
        raise LookupError("chat run is not awaiting submission")
    run.submitted_at = submitted_at


def save_connector_scope(
    db, run_id: str, scope: list[dict[str, Any]]  # noqa: ANN001
) -> None:
    """Record the external connectors this run was granted.

    Only identifiers, versions and the tool scope are stored. No credential
    and no endpoint secret ever reaches this column.
    """
    run = db.get(ChatRun, run_id)
    if run is None:
        return
    snapshot = dict(run.config_snapshot or {})
    snapshot["connectors"] = scope
    run.config_snapshot = snapshot


def attach_runtime(
    db, run_id: str, runtime_run_id: str, resource_ref: str | None  # noqa: ANN001
) -> None:
    """Associate the Runtime's own ids as soon as its handle exists.

    The run is still `pending`: only the CLI's `started` makes it `running`.
    """
    run = db.get(ChatRun, run_id)
    if run is None or run.status not in RUNNING_STATUSES:
        return
    run.runtime_run_id = runtime_run_id
    if resource_ref:
        run.resource_ref = resource_ref


def mark_running(
    db, run_id: str, started_at: datetime, resource_ref: str | None  # noqa: ANN001
) -> None:
    """Record that the CLI has started; only now does a pending run become running.

    The resource reference is stored immediately so that, after a restart, an
    operator can check whether the old process or container is still alive.
    """
    run = db.get(ChatRun, run_id)
    if run is None or run.status != "pending":
        return
    run.status = "running"
    run.started_at = started_at
    if resource_ref:
        run.resource_ref = resource_ref
    session = db.get(ChatSession, run.session_id)
    if session is not None:
        session.cli_launch_state = "started"
        # Remember which CLI and environment this chat belongs to from now on,
        # so a later environment change is reported accurately.
        session.cli_type = run.config_snapshot.get("adapter")
        session.cli_env_key = run.config_snapshot.get("cli_env_key")


def save_final(db, outcome: TurnOutcome) -> None:  # noqa: ANN001
    """Persist reply, final state, CLI reference and usage in one short transaction."""
    run = db.get(ChatRun, outcome.run_id)
    if run is None:
        raise LookupError("chat run not found")
    message = db.get(ChatMessage, run.assistant_message_id)
    session = db.get(ChatSession, run.session_id, with_for_update=True)

    run.status = outcome.status
    run.truncated = outcome.truncated
    run.error_category = outcome.error_category
    run.error_message = outcome.error_message
    # An outcome without ids (a failure before or outside the Runtime) must not
    # erase what was associated earlier: the operator tool needs the resource.
    if outcome.runtime_run_id:
        run.runtime_run_id = outcome.runtime_run_id
    if outcome.resource_ref:
        run.resource_ref = outcome.resource_ref
    run.started_at = outcome.started_at
    run.ended_at = outcome.ended_at

    if message is not None:
        if outcome.text is not None:
            message.content = outcome.text
        message.status = outcome.status
        message.truncated = outcome.truncated
        message.error_code = outcome.error_category
        message.error_message = outcome.error_message

    if session is not None:
        if session.current_run_id == run.id:
            session.current_run_id = None
        if outcome.block_code:
            session.status = "blocked"
            session.blocked_code = outcome.block_code
            session.blocked_message = blocked_message(outcome.block_code)
        elif session.current_run_id is None:
            session.status = "idle"
            session.blocked_code = None
            session.blocked_message = None
        if outcome.session_ref:
            session.cli_type = run.config_snapshot.get("adapter")
            session.cli_session_id = outcome.session_ref[:191]
            session.cli_env_key = run.config_snapshot.get("cli_env_key")
        session.updated_at = utc_now()
    _write_usage(db, run, outcome.usage)


def _write_usage(db, run: ChatRun, total: UsageTotal) -> None:  # noqa: ANN001
    existing = db.get(ChatUsage, run.id)
    if not total.reported:
        if existing is not None:
            db.delete(existing)
        return
    values = {
        "cli": run.config_snapshot.get("adapter") or "",
        "model": run.config_snapshot.get("model_id"),
        "aggregation": total.aggregation,
        "input_tokens": total.input_tokens,
        "output_tokens": total.output_tokens,
        "cache_read_tokens": total.cache_read_tokens,
        "cache_write_tokens": total.cache_write_tokens,
        "source": total.source[:64] if total.source else None,
        "cost": total.cost,
        "currency": total.currency,
        "cost_source": total.cost_source[:64] if total.cost_source else None,
        "is_estimated": total.is_estimated,
        "price_source": total.price_source[:120] if total.price_source else None,
        "price_version": total.price_version,
    }
    if existing is None:
        db.add(ChatUsage(run_id=run.id, **values))
    else:
        for key, value in values.items():
            setattr(existing, key, value)


def append_trace_events(db, records: list[TraceRecord]) -> None:  # noqa: ANN001
    """Write normalized trace events once; duplicate sequences are ignored."""
    for record in records:
        if db.get(ChatRunEvent, (record.run_id, record.sequence)) is not None:
            continue
        db.add(
            ChatRunEvent(
                run_id=record.run_id,
                sequence=record.sequence,
                type=record.type,
                stream=record.stream,
                error_category=record.error_category,
                final_status=record.final_status,
                trace=dict(record.trace),
                created_at=record.created_at,
            )
        )


def load_trace(  # noqa: ANN001
    db, cfg: ChatConfig, session_id: str, run_id: str
) -> dict[str, Any]:
    """Return one run's trace, scoped to a session this identity owns."""
    session = get_session(db, cfg, session_id)
    run = db.get(ChatRun, run_id)
    if run is None or run.session_id != session_id:
        raise ChatError(404, "NOT_FOUND", "运行记录不存在")
    rows = list(
        db.scalars(
            select(ChatRunEvent)
            .where(ChatRunEvent.run_id == run_id)
            .order_by(ChatRunEvent.sequence.asc())
        )
    )
    usage = db.get(ChatUsage, run_id)
    return trace_payload(run, session, rows, usage)


def trace_payload(  # noqa: ANN001
    run: ChatRun,
    session: ChatSession,
    rows: list[ChatRunEvent],
    usage: ChatUsage | None,
) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    cli_session_id: str | None = None
    for row in rows:
        trace = dict(row.trace or {})
        ref = trace.get("session_ref")
        if cli_session_id is None and isinstance(ref, str) and ref:
            cli_session_id = ref
        events.append(
            {
                **trace,
                "sequence": row.sequence,
                "type": row.type,
                "timestamp": iso(row.created_at),
                "stream": row.stream,
                "error_category": row.error_category,
                "final_status": row.final_status,
            }
        )
    config = run.config_snapshot or {}
    return {
        "session_id": run.session_id,
        "run_id": run.id,
        "request_id": run.request_id,
        "runtime_run_id": run.runtime_run_id,
        "status": run.status,
        "error": error_payload(run.error_category, run.error_message),
        "timestamps": {
            "created_at": iso(run.created_at),
            "submitted_at": iso(run.submitted_at),
            "started_at": iso(run.started_at),
            "ended_at": iso(run.ended_at),
        },
        "context": {
            "adapter": config.get("adapter"),
            "environment": config.get("environment"),
            "model": config.get("model_id"),
            "permission_mode": config.get("permission_mode"),
            "workspace_ref": session.workspace_ref,
            "cli_env_key": config.get("cli_env_key"),
            "cli_session_id": cli_session_id or session.cli_session_id,
        },
        "usage": _usage_payload(usage),
        "events": events,
    }


def recover_interrupted(db) -> dict[str, int]:  # noqa: ANN001
    """Mark runs left pending/running by a restart. Nothing is re-run."""
    statement = select(ChatRun).where(ChatRun.status.in_(RUNNING_STATUSES))
    counts = {"failed": 0, "blocked": 0}
    now = utc_now()
    for run in db.scalars(statement):
        # A run handed to the Runtime may have a live CLI behind it, even if its
        # `running` state was never saved; one never handed over cannot. Runs
        # marked running before `submitted_at` existed count as handed over.
        submitted = run.submitted_at is not None or run.status == "running"
        run.status = "failed"
        run.error_category = "service_interrupted"
        run.error_message = SAFE_MESSAGES["service_interrupted"]
        run.ended_at = now
        message = db.get(ChatMessage, run.assistant_message_id)
        if message is not None:
            message.status = "failed"
            message.error_code = "service_interrupted"
            message.error_message = SAFE_MESSAGES["service_interrupted"]
        session = db.get(ChatSession, run.session_id, with_for_update=True)
        if session is not None:
            if session.current_run_id == run.id:
                session.current_run_id = None
            if submitted:
                # The old process may still be alive; it must be checked first.
                session.status = "blocked"
                session.blocked_code = "service_interrupted_unconfirmed"
                session.blocked_message = blocked_message("service_interrupted_unconfirmed")
                counts["blocked"] += 1
            elif session.status == "running":
                session.status = "idle"
            session.updated_at = now
        counts["failed"] += 1
    return counts
