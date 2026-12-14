"""Synchronous, tenant-scoped storage for the teaching Inbox.

All writes are short transactions. CLI calls happen only after a transaction
commits; nothing in this module starts a process or performs HTTP.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from ..chat.storage import iso
from ..db.ids import new_id
from ..db.models import (
    InboxAction,
    InboxAdvancement,
    InboxBackgroundRun,
    InboxBatch,
    InboxBatchEvent,
    InboxEvent,
    InboxProposal,
    InboxSource,
    InboxTracking,
    InboxWorkItem,
    Task,
    TaskDraftRecord,
    utc_now,
)
from ..mcp.storage import create_draft
from ..tasks.storage import TaskDraft
from .config import (
    AUTO_RULE_ID,
    AUTO_RULE_VERSION,
    POLICY_ID,
    POLICY_VERSION,
    PROCESSOR_VERSION,
    InboxConfig,
    default_fixture_config,
)
from .errors import InboxError, conflict, invalid, not_found

DISPOSITIONS = frozenset(
    {
        "ignore",
        "summary",
        "notify",
        "human_todo",
        "existing_task",
        "task_candidate",
    }
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def truncate_text(text: str, limit: int) -> tuple[str, bool, int]:
    """Truncate on a UTF-8 boundary; original byte count is always preserved."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False, len(raw)
    return raw[:limit].decode("utf-8", "ignore"), True, len(raw)


def triage(fixture: dict[str, Any], owner_user_id: str) -> tuple[str, str]:
    """Server-side classification. Request text can never change this result."""
    priority = str(fixture.get("priority") or "P2")
    reason = str(fixture.get("reason") or "ordinary_group_message")
    if priority == "IGNORE":
        return "IGNORE", reason or "registered_noise"
    directed = fixture.get("directed_to") == "owner" or fixture.get("directed_to") == owner_user_id
    if fixture.get("urgent") is True and directed:
        return "P0", "directed_and_registered_urgent_signal"
    if fixture.get("direct") is True or directed:
        return "P1", reason or "private_or_explicit_mention"
    return "P2", "not_directed_ordinary_message"


# ----- source and events ------------------------------------------------


def ensure_source(db, cfg: InboxConfig, identity_id: str, owner_user_id: str) -> InboxSource:
    row = db.scalar(
        select(InboxSource).where(
            InboxSource.identity_id == identity_id,
            InboxSource.owner_user_id == owner_user_id,
            InboxSource.kind == "mock_local",
            InboxSource.name == "local-teaching",
        )
    )
    if row is None:
        now = utc_now()
        row = InboxSource(
            id=new_id(),
            identity_id=identity_id,
            owner_user_id=owner_user_id,
            kind="mock_local",
            name="local-teaching",
            enabled=cfg.mock_enabled,
            fixture_config=default_fixture_config(),
            version=1,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
    elif row.enabled != cfg.mock_enabled:
        row.enabled = cfg.mock_enabled
        row.updated_at = utc_now()
    return row


def insert_event(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    source: InboxSource,
    fixture_id: str,
    external_event_id: str,
    text: str | None,
    now: datetime,
) -> tuple[InboxEvent, bool]:
    fixtures = ((source.fixture_config or {}).get("fixtures") or {})
    fixture = fixtures.get(fixture_id)
    if not isinstance(fixture, dict):
        raise invalid("未登记的 Mock fixture", ["fixture_id"])
    if not source.enabled:
        raise InboxError(403, "MOCK_SOURCE_DISABLED", "教学 Mock 来源未启用")
    if not isinstance(external_event_id, str) or not external_event_id.strip():
        raise invalid("外部事件 ID 不能为空", ["external_event_id"])
    if len(external_event_id.encode("utf-8")) > 191:
        raise invalid("外部事件 ID 过长", ["external_event_id"])
    raw_text = text if text is not None else str(fixture.get("text") or "")
    if not isinstance(raw_text, str):
        raise invalid("消息正文格式不正确", ["text"])
    body, truncated, size = truncate_text(raw_text, cfg.max_text_bytes)
    existing = db.scalar(
        select(InboxEvent).where(
            InboxEvent.identity_id == identity_id,
            InboxEvent.owner_user_id == owner_user_id,
            InboxEvent.source_instance_id == source.id,
            InboxEvent.external_event_id == external_event_id.strip(),
        )
    )
    if existing is not None:
        return existing, True
    priority, reason = triage(fixture, owner_user_id)
    status = "ignored" if priority == "IGNORE" else "pending"
    row = InboxEvent(
        id=new_id(),
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        source_instance_id=source.id,
        external_event_id=external_event_id.strip(),
        chat_id=str(fixture.get("chat_id") or ""),
        thread_id=str(fixture.get("thread_id") or ""),
        sender_id=str(fixture.get("sender_id") or "mock-sender"),
        text=body,
        text_bytes=size,
        priority=priority,
        triage_reason=reason,
        status=status,
        batch_id=None,
        truncated=truncated,
        occurred_at=now,
        received_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    try:
        # A savepoint keeps a lost race from rolling back the caller's whole
        # transaction; the database unique key remains the final authority.
        with db.begin_nested():
            db.flush()
        return row, False
    except IntegrityError:
        existing = db.scalar(
            select(InboxEvent).where(
                InboxEvent.identity_id == identity_id,
                InboxEvent.owner_user_id == owner_user_id,
                InboxEvent.source_instance_id == source.id,
                InboxEvent.external_event_id == external_event_id.strip(),
            )
        )
        if existing is None:
            raise
        return existing, True


def event_payload(row: InboxEvent) -> dict[str, Any]:
    return {
        "event_id": row.id,
        "source_instance_id": row.source_instance_id,
        "external_event_id": row.external_event_id,
        "priority": row.priority,
        "triage_reason": row.triage_reason,
        "status": row.status,
        "batch_id": row.batch_id,
        "text": row.text,
        "truncated": bool(row.truncated),
        "text_bytes": row.text_bytes,
        "thread_id": row.thread_id,
        "occurred_at": iso(row.occurred_at),
        "received_at": iso(row.received_at),
    }


def _offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    if not cursor.isdigit() or len(cursor) > 12:
        raise invalid("分页游标不正确", ["cursor"])
    return int(cursor)


def page_rows(rows: Sequence[Any], cursor: str | None, limit: int) -> tuple[list[Any], str | None, str | None]:
    offset = _offset(cursor)
    selected = list(rows[offset : offset + limit])
    more = offset + limit < len(rows)
    return selected, str(offset + limit) if more else None, str(offset + len(selected) - 1) if selected else None


def list_events(
    db,
    identity_id: str,
    owner_user_id: str,
    cursor: str | None,
    limit: int,
) -> dict[str, Any]:
    rows = db.scalars(
        select(InboxEvent)
        .where(InboxEvent.identity_id == identity_id, InboxEvent.owner_user_id == owner_user_id)
        .order_by(InboxEvent.received_at.desc(), InboxEvent.id.desc())
    ).all()
    selected, next_cursor, last = page_rows(rows, cursor, limit)
    return {
        "events": [event_payload(row) for row in selected],
        "next_cursor": next_cursor,
        "last_cursor": last,
    }


# ----- batch claiming ---------------------------------------------------


def _input_payload(
    batch_id: str,
    events: Sequence[InboxEvent],
    candidates: Sequence[Task],
) -> dict[str, Any]:
    return {
        "schema_version": PROCESSOR_VERSION,
        "batch_id": batch_id,
        "instruction": "只返回 batch_id、summary、proposals；不得调用工具或创建任务",
        "dispositions": sorted(DISPOSITIONS),
        "events": [
            {
                "event_id": row.id,
                "source_instance_id": row.source_instance_id,
                "chat_id": row.chat_id,
                "thread_id": row.thread_id,
                "sender_id": row.sender_id,
                "text": row.text,
                "truncated": bool(row.truncated),
            }
            for row in events
        ],
        "candidate_tasks": [
            {"task_id": row.id, "title": row.title, "status": row.status} for row in candidates
        ],
    }


def claim_batch(
    db,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    now: datetime,
) -> InboxBatch | None:
    """Claim one fixed group in a short transaction. No CLI call happens here."""
    pending = db.scalars(
        select(InboxEvent)
        .where(
            InboxEvent.identity_id == identity_id,
            InboxEvent.owner_user_id == owner_user_id,
            InboxEvent.status == "pending",
        )
        .order_by(InboxEvent.received_at, InboxEvent.id)
        .limit(300)
    ).all()
    if not pending:
        return None
    waits = {"P0": 0.0, "P1": cfg.p1_waiting_duration, "P2": cfg.p2_waiting_duration}
    groups: dict[tuple[str, str, str], list[InboxEvent]] = {}
    for row in pending:
        thread = row.thread_id if row.thread_id else row.id
        if row.priority == "P0":
            thread = row.id
        key = (row.priority, row.source_instance_id, thread)
        groups.setdefault(key, []).append(row)
    ordered = sorted(
        groups.items(),
        key=lambda item: (
            {"P0": 0, "P1": 1, "P2": 2}.get(item[0][0], 3),
            item[1][0].received_at,
            item[0][1],
            item[0][2],
        ),
    )
    selected_key: tuple[str, str, str] | None = None
    for key, rows in ordered:
        cutoff = rows[0].received_at + timedelta(seconds=waits.get(key[0], cfg.p2_waiting_duration))
        if now >= cutoff:
            selected_key = key
            break
    if selected_key is None:
        return None
    priority, source_id, thread = selected_key
    locked = db.scalars(
        select(InboxEvent)
        .where(
            InboxEvent.identity_id == identity_id,
            InboxEvent.owner_user_id == owner_user_id,
            InboxEvent.source_instance_id == source_id,
            InboxEvent.status == "pending",
        )
        .order_by(InboxEvent.received_at, InboxEvent.id)
        .with_for_update()
    ).all()
    members = [row for row in locked if (row.thread_id or row.id) == thread and row.priority == priority][
        : cfg.max_batch_events
    ]
    if not members:
        return None
    batch_id = new_id()
    candidates = db.scalars(
        select(Task)
        .where(
            Task.identity_id == identity_id,
            Task.status.in_(("queued", "running", "waiting_confirmation", "succeeded")),
        )
        .order_by(Task.created_at.desc(), Task.id.desc())
        .limit(20)
    ).all()
    payload = _input_payload(batch_id, members, candidates)
    overflow = len(_json(payload).encode("utf-8")) > cfg.max_batch_bytes
    if not overflow:
        payload["candidate_tasks"] = []
        overflow = len(_json(payload).encode("utf-8")) > cfg.max_batch_bytes
    batch = InboxBatch(
        id=batch_id,
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        source_instance_id=source_id,
        priority=priority,
        thread_id=thread,
        status="processing",
        active_attempt=1,
        attempt_count=1,
        next_retry_at=None,
        input_cutoff=now,
        processor_version=PROCESSOR_VERSION,
        input_digest=_digest(payload),
        started_at=now,
        finished_at=now if overflow else None,
        error_code="input_too_large" if overflow else None,
        error_message="固定输入超过 64 KiB，未启动分析" if overflow else None,
        created_at=now,
        updated_at=now,
    )
    db.add(batch)
    db.flush()
    for ordinal, event in enumerate(members, start=1):
        db.add(
            InboxBatchEvent(
                id=new_id(),
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                batch_id=batch_id,
                event_id=event.id,
                ordinal=ordinal,
                created_at=now,
            )
        )
    changed = db.execute(
        update(InboxEvent)
        .where(
            InboxEvent.id.in_([row.id for row in members]),
            InboxEvent.identity_id == identity_id,
            InboxEvent.owner_user_id == owner_user_id,
            InboxEvent.status == "pending",
        )
        .values(status="failed" if overflow else "processing", batch_id=batch_id, updated_at=now)
    ).rowcount
    if changed != len(members):
        # A concurrent transaction changed one of the rows: rollback as a whole.
        raise InboxError(409, "INBOX_BATCH_RACE", "事件状态发生变化，请重试扫描")
    db.flush()
    return batch


def batch_members(db, identity_id: str, batch_id: str) -> list[InboxEvent]:
    rows = db.scalars(
        select(InboxEvent)
        .join(InboxBatchEvent, InboxBatchEvent.event_id == InboxEvent.id)
        .where(
            InboxBatchEvent.identity_id == identity_id,
            InboxBatchEvent.batch_id == batch_id,
        )
        .order_by(InboxBatchEvent.ordinal)
    ).all()
    return list(rows)


def batch_detail(db, identity_id: str, owner_user_id: str, batch_id: str) -> dict[str, Any]:
    batch = db.scalar(
        select(InboxBatch).where(
            InboxBatch.id == batch_id,
            InboxBatch.identity_id == identity_id,
            InboxBatch.owner_user_id == owner_user_id,
        )
    )
    if batch is None:
        raise not_found("批次")
    events = batch_members(db, identity_id, batch_id)
    runs = db.scalars(
        select(InboxBackgroundRun)
        .where(
            InboxBackgroundRun.identity_id == identity_id,
            InboxBackgroundRun.owner_user_id == owner_user_id,
            InboxBackgroundRun.batch_id == batch_id,
        )
        .order_by(InboxBackgroundRun.attempt_no)
    ).all()
    proposals = db.scalars(
        select(InboxProposal)
        .where(
            InboxProposal.identity_id == identity_id,
            InboxProposal.owner_user_id == owner_user_id,
            InboxProposal.batch_id == batch_id,
        )
        .order_by(InboxProposal.created_at, InboxProposal.id)
    ).all()
    return {
        "batch_id": batch.id,
        "status": batch.status,
        "active_attempt": batch.active_attempt,
        "attempt_count": batch.attempt_count,
        "next_retry_at": iso(batch.next_retry_at),
        "error": {"code": batch.error_code, "message": batch.error_message}
        if batch.error_code
        else None,
        "event_ids": [row.id for row in events],
        "runs": [run_payload(row) for row in runs],
        "proposals": [
            {
                "proposal_id": row.id,
                "disposition": row.disposition,
                "status": row.status,
            }
            for row in proposals
        ],
    }


def run_payload(row: InboxBackgroundRun) -> dict[str, Any]:
    return {
        "run_id": row.id,
        "purpose": row.purpose,
        "status": row.status,
        "attempt_no": row.attempt_no,
        "started_at": iso(row.started_at),
        "finished_at": iso(row.finished_at),
        "cleanup_confirmed": bool(row.cleanup_confirmed),
        "error": {"code": row.error_code} if row.error_code else None,
        "usage": {
            "aggregation": row.usage_aggregation,
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
            "cache_read_tokens": row.cache_read_tokens,
            "cache_write_tokens": row.cache_write_tokens,
            "source": row.usage_source,
            "cost": None if row.cost is None else float(row.cost),
            "currency": row.currency,
            "cost_source": row.cost_source,
            "estimated": bool(row.is_estimated),
            "price_source": row.price_source,
            "price_version": row.price_version,
        },
    }


def create_run(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    purpose: str,
    batch_id: str | None,
    action_id: str | None,
    attempt_no: int,
    now: datetime,
) -> InboxBackgroundRun:
    row = InboxBackgroundRun(
        id=new_id(),
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        purpose=purpose,
        batch_id=batch_id,
        action_id=action_id,
        attempt_no=attempt_no,
        runtime_ref=None,
        status="pending",
        cli=cfg.adapter,
        model=cfg.model_id,
        environment=cfg.environment,
        usage_aggregation="unknown",
        started_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def attach_runtime(db, run_id: str, runtime_run_id: str) -> None:
    db.execute(
        update(InboxBackgroundRun)
        .where(InboxBackgroundRun.id == run_id)
        .values(runtime_ref=runtime_run_id, status="running", updated_at=utc_now())
    )


def save_run_result(
    db,
    *,
    identity_id: str,
    run_id: str,
    usage: dict[str, Any],
    status: str,
    error_code: str | None,
    cleanup_confirmed: bool,
    finished_at: datetime,
) -> InboxBackgroundRun | None:
    """Actual usage is saved independently of the business result transaction."""
    row = db.scalar(
        select(InboxBackgroundRun).where(
            InboxBackgroundRun.id == run_id,
            InboxBackgroundRun.identity_id == identity_id,
        )
    )
    if row is None:
        return None
    if str(usage.get("aggregation") or "unknown") != "unknown" or usage.get("source") is not None:
        row.usage_aggregation = str(usage.get("aggregation") or "unknown")
        row.input_tokens = usage.get("input_tokens")
        row.output_tokens = usage.get("output_tokens")
        row.cache_read_tokens = usage.get("cache_read_tokens")
        row.cache_write_tokens = usage.get("cache_write_tokens")
        row.usage_source = usage.get("source")
        row.cost = usage.get("cost")
        row.currency = usage.get("currency")
        row.cost_source = usage.get("cost_source")
        row.is_estimated = bool(usage.get("estimated"))
        row.price_source = usage.get("price_source")
        row.price_version = usage.get("price_version")
    row.status = status
    row.error_code = error_code
    row.cleanup_confirmed = bool(cleanup_confirmed)
    row.finished_at = finished_at
    row.updated_at = finished_at
    db.flush()
    return row


def mark_batch_failure(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    batch_id: str,
    attempt_no: int,
    error_code: str,
    now: datetime,
) -> InboxBatch | None:
    batch = db.scalar(
        select(InboxBatch)
        .where(
            InboxBatch.id == batch_id,
            InboxBatch.identity_id == identity_id,
            InboxBatch.owner_user_id == owner_user_id,
        )
        .with_for_update()
    )
    if batch is None or batch.status == "completed" or batch.active_attempt != attempt_no:
        return batch
    if batch.attempt_count >= cfg.max_attempts:
        batch.status = "failed"
        batch.next_retry_at = None
    else:
        batch.status = "failed"
        backoff = cfg.retry_backoffs[min(batch.attempt_count - 1, len(cfg.retry_backoffs) - 1)]
        batch.next_retry_at = now + timedelta(seconds=backoff)
    batch.error_code = error_code
    batch.error_message = {
        "input_too_large": "固定输入超过 64 KiB，未启动分析",
        "invalid_result": "分析结果不符合契约，未产生工作对象",
        "runtime_failed": "受限分析运行失败",
        "service_interrupted": "服务重启中断，等待安全核查后重试",
    }.get(error_code, "分析失败")
    batch.finished_at = now
    batch.updated_at = now
    db.flush()
    return batch


def retry_batch(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    batch_id: str,
    confirmed: bool,
    now: datetime,
) -> InboxBatch:
    batch = db.scalar(
        select(InboxBatch)
        .where(
            InboxBatch.id == batch_id,
            InboxBatch.identity_id == identity_id,
            InboxBatch.owner_user_id == owner_user_id,
        )
        .with_for_update()
    )
    if batch is None:
        raise not_found("批次")
    if batch.status == "completed":
        raise conflict("batch_completed", "批次已完成，不能重试")
    if batch.status not in {"failed", "interrupted"}:
        raise conflict("batch_not_retryable", "批次尚未处于可重试状态")
    if batch.attempt_count >= cfg.max_attempts:
        raise conflict("batch_attempts_exhausted", "同一批次最多尝试三次")
    if batch.next_retry_at is not None and now < batch.next_retry_at:
        raise conflict("batch_retry_too_early", "未到退避重试时间")
    if batch.status == "interrupted" and not confirmed:
        raise conflict("old_process_unconfirmed", "旧运行未核查，不能重试")
    active = db.scalar(
        select(InboxBackgroundRun).where(
            InboxBackgroundRun.identity_id == identity_id,
            InboxBackgroundRun.batch_id == batch_id,
            InboxBackgroundRun.status.in_(("pending", "running")),
        )
    )
    if active is not None and not confirmed:
        raise conflict("old_process_unconfirmed", "旧运行未核查，不能重试")
    batch.active_attempt += 1
    batch.attempt_count += 1
    batch.status = "processing"
    batch.next_retry_at = None
    batch.error_code = None
    batch.error_message = None
    batch.finished_at = None
    batch.started_at = now
    batch.updated_at = now
    db.flush()
    return batch


# ----- results and work objects ----------------------------------------


def _action(
    db,
    *,
    identity_id: str,
    owner_user_id: str,
    kind: str,
    idempotency_key: str,
    proposal_id: str | None = None,
    task_id: str | None = None,
    request_id: str | None = None,
    target_id: str | None = None,
    expected_version: int | None = None,
    policy_id: str | None = None,
    policy_version: str | None = None,
    status: str = "applied",
    now: datetime | None = None,
) -> InboxAction:
    now = now or utc_now()
    row = db.scalar(
        select(InboxAction).where(
            InboxAction.identity_id == identity_id,
            InboxAction.owner_user_id == owner_user_id,
            InboxAction.idempotency_key == idempotency_key,
        )
    )
    if row is not None:
        return row
    row = InboxAction(
        id=new_id(),
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        proposal_id=proposal_id,
        task_id=task_id,
        request_id=request_id,
        kind=kind,
        idempotency_key=idempotency_key,
        status=status,
        target_id=target_id,
        expected_version=expected_version,
        policy_id=policy_id,
        policy_version=policy_version,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def _work_item(
    db,
    *,
    identity_id: str,
    owner_user_id: str,
    kind: str,
    title: str,
    detail: str,
    idem_key: str,
    source_kind: str,
    source_proposal_id: str | None = None,
    source_event_ids: Sequence[str] = (),
    task_id: str | None = None,
    request_id: str | None = None,
    waiting_reason: str | None = None,
    evidence_refs: Sequence[str] = (),
    status: str = "open",
    action_id: str | None = None,
    now: datetime | None = None,
) -> InboxWorkItem:
    now = now or utc_now()
    row = db.scalar(
        select(InboxWorkItem).where(
            InboxWorkItem.identity_id == identity_id,
            InboxWorkItem.owner_user_id == owner_user_id,
            InboxWorkItem.idem_key == idem_key,
        )
    )
    if row is not None:
        return row
    row = InboxWorkItem(
        id=new_id(),
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        kind=kind,
        status=status,
        title=title[:200],
        detail=detail,
        source_kind=source_kind,
        source_proposal_id=source_proposal_id,
        source_event_ids=list(source_event_ids),
        task_id=task_id,
        request_id=request_id,
        waiting_reason=waiting_reason,
        evidence_refs=list(evidence_refs),
        expected_version=1,
        idem_key=idem_key,
        action_id=action_id,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def ensure_tracking(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    task_id: str,
    source_proposal_id: str | None,
    now: datetime,
) -> InboxTracking:
    row = db.scalar(
        select(InboxTracking).where(
            InboxTracking.identity_id == identity_id,
            InboxTracking.owner_user_id == owner_user_id,
            InboxTracking.task_id == task_id,
        )
    )
    if row is None:
        row = InboxTracking(
            id=new_id(),
            identity_id=identity_id,
            owner_user_id=owner_user_id,
            task_id=task_id,
            source_proposal_id=source_proposal_id,
            last_observed_version=0,
            next_check_at=now,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
    return row


def existing_proposals(
    db, identity_id: str, owner_user_id: str, batch_id: str
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(InboxProposal)
        .where(
            InboxProposal.identity_id == identity_id,
            InboxProposal.owner_user_id == owner_user_id,
            InboxProposal.batch_id == batch_id,
        )
        .order_by(InboxProposal.created_at, InboxProposal.id)
    ).all()
    return [
        {
            "proposal_id": row.id,
            "disposition": row.disposition,
            "source_event_ids": list(row.source_refs or []),
            "explanation": row.explanation,
            "payload": dict(row.payload or {}),
            "draft_id": row.draft_id,
            "task_id": row.task_id,
        }
        for row in rows
    ]


def apply_result(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    batch_id: str,
    attempt_no: int,
    summary: str,
    proposals: Sequence[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """One transaction: proposals, actions, work objects, events and batch state."""
    batch = db.scalar(
        select(InboxBatch)
        .where(
            InboxBatch.id == batch_id,
            InboxBatch.identity_id == identity_id,
            InboxBatch.owner_user_id == owner_user_id,
        )
        .with_for_update()
    )
    if batch is None:
        raise not_found("批次")
    if batch.status == "completed":
        return {
            "replayed": True,
            "proposals": existing_proposals(db, identity_id, owner_user_id, batch_id),
        }
    if batch.status != "processing" or batch.active_attempt != attempt_no:
        return {"stale": True, "proposals": []}

    members = batch_members(db, identity_id, batch_id)
    allowed_events = {row.id for row in members}
    created: list[dict[str, Any]] = []
    seen_tasks: set[str] = set()
    _work_item(
        db,
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        kind="summary",
        title="批次摘要",
        detail=summary,
        idem_key=f"batch:{batch_id}:summary",
        source_kind="inbox_analysis",
        source_event_ids=[row.id for row in members],
        now=now,
    )
    for item in proposals:
        row = InboxProposal(
            id=new_id(),
            identity_id=identity_id,
            owner_user_id=owner_user_id,
            batch_id=batch_id,
            proposal_key=str(item["proposal_key"]),
            disposition=str(item["disposition"]),
            source_refs=list(item["source_event_ids"]),
            payload=dict(item.get("payload") or {}),
            explanation=str(item["explanation"]),
            summary=summary,
            validation_result={"valid": True, "processor_version": PROCESSOR_VERSION},
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        disposition = row.disposition
        action_kind = {
            "ignore": "analysis_ignore",
            "summary": "analysis_summary",
            "notify": "notify_in_app",
            "human_todo": "human_todo",
            "existing_task": "task_link",
            "task_candidate": "task_draft",
        }[disposition]
        _action(
            db,
            identity_id=identity_id,
            owner_user_id=owner_user_id,
            kind=action_kind,
            idempotency_key=f"proposal:{row.id}:{action_kind}",
            proposal_id=row.id,
            now=now,
        )
        if disposition == "notify":
            _work_item(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                kind="notify",
                title=str(item["payload"]["title"]),
                detail=row.explanation,
                idem_key=f"proposal:{row.id}:notify",
                source_kind="inbox_analysis",
                source_proposal_id=row.id,
                source_event_ids=row.source_refs,
                now=now,
            )
        elif disposition == "human_todo":
            payload = item["payload"]
            _work_item(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                kind="human_todo",
                title=str(payload["title"]),
                detail=str(payload.get("detail") or ""),
                idem_key=f"proposal:{row.id}:human_todo",
                source_kind="inbox_analysis",
                source_proposal_id=row.id,
                source_event_ids=row.source_refs,
                now=now,
            )
        elif disposition == "existing_task":
            task_id = str(item["payload"]["existing_task_id"])
            ensure_tracking(
                db,
                cfg=cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                task_id=task_id,
                source_proposal_id=row.id,
                now=now,
            )
            _work_item(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                kind="task_link",
                title="关联已有任务",
                detail=row.explanation,
                idem_key=f"proposal:{row.id}:task_link",
                source_kind="inbox_analysis",
                source_proposal_id=row.id,
                source_event_ids=row.source_refs,
                task_id=task_id,
                now=now,
            )
        elif disposition == "task_candidate":
            payload = item["payload"]
            draft = TaskDraft(
                title=str(payload["title"]),
                goal=str(payload["goal"]),
                acceptance_criteria=tuple(str(payload["acceptance_criteria"]).splitlines()),
                source_session_id=None,
                input_template_id=None,
            )
            draft_row = create_draft(
                db,
                identity_id=identity_id,
                agent_id=cfg.agent_id,
                session_id="",
                source_chat_run_id="",
                draft=draft,
                ttl_seconds=cfg.draft_ttl_seconds,
                now=now,
            )
            draft_row.source_kind = "inbox"
            draft_row.owner_user_id = owner_user_id
            draft_row.batch_id = batch_id
            draft_row.proposal_id = row.id
            draft_row.session_id = None
            draft_row.source_chat_run_id = None
            row.draft_id = draft_row.id
        created.append(
            {
                "proposal_id": row.id,
                "disposition": disposition,
                "source_event_ids": row.source_refs,
                "explanation": row.explanation,
                "payload": row.payload,
                "draft_id": row.draft_id,
                "task_id": row.task_id,
            }
        )
        if row.source_refs and set(row.source_refs).issubset(allowed_events):
            db.execute(
                update(InboxEvent)
                .where(
                    InboxEvent.id.in_(row.source_refs),
                    InboxEvent.identity_id == identity_id,
                    InboxEvent.owner_user_id == owner_user_id,
                    InboxEvent.batch_id == batch_id,
                    InboxEvent.status == "processing",
                )
                .values(status="processed", updated_at=now)
            )
    # Anything not referenced by a proposal still finished processing.
    db.execute(
        update(InboxEvent)
        .where(
            InboxEvent.batch_id == batch_id,
            InboxEvent.identity_id == identity_id,
            InboxEvent.owner_user_id == owner_user_id,
            InboxEvent.status == "processing",
        )
        .values(status="processed", updated_at=now)
    )
    batch.status = "completed"
    batch.finished_at = now
    batch.updated_at = now
    db.flush()
    return {"replayed": False, "stale": False, "proposals": created}


def proposal_payload(
    db,
    row: InboxProposal,
    *,
    identity_id: str,
    owner_user_id: str,
    now: datetime,
) -> dict[str, Any]:
    events = db.scalars(
        select(InboxEvent).where(
            InboxEvent.identity_id == identity_id,
            InboxEvent.owner_user_id == owner_user_id,
            InboxEvent.id.in_(row.source_refs or []),
        )
    ).all()
    draft = None
    if row.draft_id:
        draft = db.get(TaskDraftRecord, row.draft_id)
    task = db.get(Task, row.task_id) if row.task_id else None
    actions = db.scalars(
        select(InboxAction).where(
            InboxAction.identity_id == identity_id,
            InboxAction.owner_user_id == owner_user_id,
            InboxAction.proposal_id == row.id,
        )
    ).all()
    draft_status = None
    expires_at = None
    if draft is not None:
        from ..mcp.storage import effective_status

        draft_status = effective_status(draft, now)
        expires_at = iso(draft.expires_at)
    return {
        "proposal_id": row.id,
        "batch_id": row.batch_id,
        "proposal_key": row.proposal_key,
        "disposition": row.disposition,
        "source_events": [
            {
                "event_id": event.id,
                "text": event.text,
                "priority": event.priority,
                "triage_reason": event.triage_reason,
            }
            for event in events
        ],
        "explanation": row.explanation,
        "payload": dict(row.payload or {}),
        "summary": row.summary,
        "draft_status": draft_status,
        "expires_at": expires_at,
        "task_id": row.task_id,
        "task_status": task.status if task is not None else None,
        "can_confirm": row.disposition == "task_candidate" and draft_status == "pending",
        "can_cancel": row.disposition == "task_candidate" and draft_status in {"pending", "confirmed"},
        "actions": [
            {
                "action_id": action.id,
                "kind": action.kind,
                "status": action.status,
                "target_id": action.target_id,
            }
            for action in actions
        ],
    }


def get_proposal(
    db, identity_id: str, owner_user_id: str, proposal_id: str
) -> InboxProposal:
    row = db.scalar(
        select(InboxProposal).where(
            InboxProposal.id == proposal_id,
            InboxProposal.identity_id == identity_id,
            InboxProposal.owner_user_id == owner_user_id,
        )
    )
    if row is None:
        raise not_found("建议")
    return row


def list_proposals(
    db,
    identity_id: str,
    owner_user_id: str,
    cursor: str | None,
    limit: int,
    now: datetime,
) -> dict[str, Any]:
    rows = db.scalars(
        select(InboxProposal)
        .where(
            InboxProposal.identity_id == identity_id,
            InboxProposal.owner_user_id == owner_user_id,
        )
        .order_by(InboxProposal.created_at.desc(), InboxProposal.id.desc())
    ).all()
    selected, next_cursor, last = page_rows(rows, cursor, limit)
    from ..mcp.storage import effective_status

    items = []
    for row in selected:
        draft = db.get(TaskDraftRecord, row.draft_id) if row.draft_id else None
        items.append(
            {
                "proposal_id": row.id,
                "batch_id": row.batch_id,
                "disposition": row.disposition,
                "source_event_ids": list(row.source_refs or []),
                "draft_status": effective_status(draft, now) if draft is not None else None,
                "task_id": row.task_id,
                "created_at": iso(row.created_at),
            }
        )
    return {"proposals": items, "next_cursor": next_cursor, "last_cursor": last}


def confirm_proposal(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    proposal_id: str,
    tasks,
    now: datetime,
) -> dict[str, Any]:
    """Confirm one Inbox draft in the same transaction as TaskService.create_in."""
    from contextvars import Token

    from ..auth.context import current_identity
    from ..mcp.storage import confirm_draft, consume_draft, get_draft

    row = get_proposal(db, identity_id, owner_user_id, proposal_id)
    if row.task_id:
        task = db.get(Task, row.task_id)
        if task is None:
            raise not_found("任务")
        return {
            "proposal_id": row.id,
            "task_id": task.id,
            "task_status": task.status,
            "consumed_at": iso(task.created_at),
            "reused": True,
        }
    if row.disposition != "task_candidate" or not row.draft_id:
        raise conflict("proposal_not_confirmable", "只有待确认任务建议可以确认")
    draft = get_draft(db, identity_id, row.draft_id, for_update=True)
    if draft.source_kind != "inbox" or draft.owner_user_id != owner_user_id or draft.proposal_id != row.id:
        raise conflict("draft_scope_mismatch", "草案与建议不匹配")
    if draft.status == "consumed" and draft.task_id:
        task = db.get(Task, draft.task_id)
        if task is None:
            raise not_found("任务")
        row.task_id = task.id
        row.status = "consumed"
        db.flush()
        return {
            "proposal_id": row.id,
            "task_id": task.id,
            "task_status": task.status,
            "consumed_at": iso(task.created_at),
            "reused": True,
        }
    if draft.status == "pending":
        confirm_draft(db, identity_id, row.draft_id, owner_user_id, now, session_id=None)
    original = TaskDraft(
        title=draft.title,
        goal=draft.goal,
        acceptance_criteria=tuple(draft.acceptance_criteria or ()),
        source_session_id=None,
        input_template_id=draft.input_template_id,
    )
    token: Token[str | None] = current_identity.set(identity_id)
    try:
        task = tasks.create_in(db, original)
    finally:
        current_identity.reset(token)
    task.source_proposal_id = row.id
    task.version = 1
    db.flush()
    consume_draft(db, identity_id, row.draft_id, task, None, now)
    ensure_tracking(
        db,
        cfg=cfg,
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        task_id=task.id,
        source_proposal_id=row.id,
        now=now,
    )
    _action(
        db,
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        kind="create_task",
        idempotency_key=f"proposal:{row.id}:create_task",
        proposal_id=row.id,
        task_id=task.id,
        target_id=task.id,
        policy_id=AUTO_RULE_ID if row.status == "auto_accepted" else None,
        policy_version=AUTO_RULE_VERSION if row.status == "auto_accepted" else None,
        now=now,
    )
    row.task_id = task.id
    row.status = "consumed"
    row.updated_at = now
    db.flush()
    return {
        "proposal_id": row.id,
        "task_id": task.id,
        "task_status": task.status,
        "consumed_at": iso(now),
        "reused": False,
    }


def cancel_proposal(
    db,
    *,
    identity_id: str,
    owner_user_id: str,
    proposal_id: str,
    now: datetime,
) -> dict[str, Any]:
    from ..mcp.storage import cancel_draft

    row = get_proposal(db, identity_id, owner_user_id, proposal_id)
    if row.task_id:
        raise conflict("task_exists", "任务已创建，请用原 Task 接口停止")
    if row.disposition != "task_candidate" or not row.draft_id:
        raise conflict("proposal_not_cancellable", "该建议没有可取消的草案")
    cancel_draft(db, identity_id, row.draft_id, now, session_id=None)
    row.status = "cancelled"
    row.updated_at = now
    _action(
        db,
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        kind="cancel_draft",
        idempotency_key=f"proposal:{row.id}:cancel_draft",
        proposal_id=row.id,
        status="applied",
        now=now,
    )
    db.flush()
    return {"proposal_id": row.id, "draft_status": "cancelled", "task_id": None}


def list_work_items(
    db,
    identity_id: str,
    owner_user_id: str,
    cursor: str | None,
    limit: int,
) -> dict[str, Any]:
    rows = db.scalars(
        select(InboxWorkItem)
        .where(
            InboxWorkItem.identity_id == identity_id,
            InboxWorkItem.owner_user_id == owner_user_id,
        )
        .order_by(InboxWorkItem.created_at.desc(), InboxWorkItem.id.desc())
    ).all()
    selected, next_cursor, last = page_rows(rows, cursor, limit)
    return {
        "work_items": [work_item_payload(row) for row in selected],
        "next_cursor": next_cursor,
        "last_cursor": last,
    }


def work_item_payload(row: InboxWorkItem) -> dict[str, Any]:
    return {
        "work_item_id": row.id,
        "kind": row.kind,
        "status": row.status,
        "title": row.title,
        "detail": row.detail,
        "source_kind": row.source_kind,
        "source_proposal_id": row.source_proposal_id,
        "source_event_ids": list(row.source_event_ids or []),
        "task_id": row.task_id,
        "request_id": row.request_id,
        "waiting_reason": row.waiting_reason,
        "evidence_refs": list(row.evidence_refs or []),
        "expected_version": row.expected_version,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }


def get_work_item(
    db, identity_id: str, owner_user_id: str, work_item_id: str
) -> InboxWorkItem:
    row = db.scalar(
        select(InboxWorkItem).where(
            InboxWorkItem.id == work_item_id,
            InboxWorkItem.identity_id == identity_id,
            InboxWorkItem.owner_user_id == owner_user_id,
        )
    )
    if row is None:
        raise not_found("工作项")
    return row


def resolve_todo(
    db,
    *,
    identity_id: str,
    owner_user_id: str,
    work_item_id: str,
    status: str,
    expected_version: int,
    request_id: str,
    now: datetime,
) -> dict[str, Any]:
    if status not in {"done", "dismissed"}:
        raise invalid("待办状态不正确", ["status"])
    if not request_id or len(request_id) > 64:
        raise invalid("request_id 不正确", ["request_id"])
    row = get_work_item(db, identity_id, owner_user_id, work_item_id)
    if row.kind != "human_todo":
        raise conflict("not_human_todo", "任务等待不能通过待办接口处理")
    signature = _digest({"status": status, "expected_version": expected_version})
    if row.resolved_request_id == request_id:
        if row.status == status:
            return {
                "work_item_id": row.id,
                "status": row.status,
                "expected_version": row.expected_version,
                "request_id": request_id,
                "reused": True,
            }
        raise conflict("request_id_conflict", "相同 request_id 不能用于不同结果")
    changed = db.execute(
        update(InboxWorkItem)
        .where(
            InboxWorkItem.id == row.id,
            InboxWorkItem.identity_id == identity_id,
            InboxWorkItem.owner_user_id == owner_user_id,
            InboxWorkItem.kind == "human_todo",
            InboxWorkItem.status == "open",
            InboxWorkItem.expected_version == expected_version,
            InboxWorkItem.resolved_request_id.is_(None),
        )
        .values(
            status=status,
            expected_version=InboxWorkItem.expected_version + 1,
            resolved_request_id=request_id,
            updated_at=now,
        )
    ).rowcount
    if changed != 1:
        db.refresh(row)
        if row.resolved_request_id == request_id and row.status == status:
            return {
                "work_item_id": row.id,
                "status": row.status,
                "expected_version": row.expected_version,
                "request_id": request_id,
                "reused": True,
            }
        raise conflict("version_conflict", "待办版本已变化，请刷新后重试")
    db.flush()
    return {
        "work_item_id": row.id,
        "status": status,
        "expected_version": expected_version + 1,
        "request_id": request_id,
        "reused": False,
    }


# ----- tracking ---------------------------------------------------------


def tracking_payload(row: InboxTracking) -> dict[str, Any]:
    return {
        "task_id": row.task_id,
        "status": row.status,
        "last_observed_version": row.last_observed_version,
        "current_request_id": row.current_request_id,
        "next_check_at": iso(row.next_check_at),
    }


def sync_tracking(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    now: datetime,
) -> list[dict[str, Any]]:
    """Refresh due trackings from committed Task state. Returns waiting clarifications."""
    rows = db.scalars(
        select(InboxTracking)
        .where(
            InboxTracking.identity_id == identity_id,
            InboxTracking.owner_user_id == owner_user_id,
            InboxTracking.status == "active",
            InboxTracking.next_check_at <= now,
        )
        .order_by(InboxTracking.next_check_at, InboxTracking.id)
    ).all()
    waiting: list[dict[str, Any]] = []
    for tracking in rows:
        task = db.scalar(
            select(Task).where(
                Task.id == tracking.task_id, Task.identity_id == identity_id
            )
        )
        if task is None:
            tracking.status = "unavailable"
            tracking.next_check_at = now
            tracking.updated_at = now
            continue
        previous_request = tracking.current_request_id
        request_id = task.confirmation_request_id if task.status == "waiting_confirmation" else None
        unchanged = (
            tracking.last_observed_version == task.version
            and previous_request == request_id
        )
        tracking.last_observed_version = task.version
        tracking.current_request_id = request_id
        tracking.current_request_version = (
            int(task.confirmation_expected_version)
            if task.confirmation_expected_version is not None
            else None
        )
        tracking.next_check_at = now + timedelta(seconds=cfg.track_seconds)
        tracking.updated_at = now
        if unchanged:
            continue
        if request_id:
            db.execute(
                update(InboxWorkItem)
                .where(
                    InboxWorkItem.identity_id == identity_id,
                    InboxWorkItem.owner_user_id == owner_user_id,
                    InboxWorkItem.task_id == task.id,
                    InboxWorkItem.kind == "task_waiting",
                    InboxWorkItem.request_id != request_id,
                )
                .values(status="obsolete", updated_at=now)
            )
            reason = task.confirmation_question or "任务等待员工确认"
            _work_item(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                kind="task_waiting",
                title="需要你确认任务问题",
                detail=str(task.confirmation_type or "clarification"),
                idem_key=f"task:{task.id}:request:{request_id}",
                source_kind="inbox_tracking",
                source_proposal_id=tracking.source_proposal_id,
                task_id=task.id,
                request_id=request_id,
                waiting_reason=reason,
                status="open",
                now=now,
            )
            waiting.append(
                {
                    "task_id": task.id,
                    "request_id": request_id,
                    "version": int(task.version),
                    "question": reason,
                    "question_type": str(task.confirmation_type or "clarification"),
                }
            )
        if not request_id and previous_request:
            db.execute(
                update(InboxWorkItem)
                .where(
                    InboxWorkItem.identity_id == identity_id,
                    InboxWorkItem.owner_user_id == owner_user_id,
                    InboxWorkItem.task_id == task.id,
                    InboxWorkItem.kind == "task_waiting",
                    InboxWorkItem.request_id == previous_request,
                )
                .values(status="obsolete", updated_at=now)
            )
        if task.status in {"queued", "running"}:
            detail = "任务已排队" if task.status == "queued" else "任务执行中"
            _work_item(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                kind="task_link",
                title=detail,
                detail=detail,
                idem_key=f"task:{task.id}:progress",
                source_kind="inbox_tracking",
                source_proposal_id=tracking.source_proposal_id,
                task_id=task.id,
                status="open",
                now=now,
            )
        elif task.status == "succeeded":
            accepted = task.review_status == "accepted"
            _work_item(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                kind="task_delivery",
                title="已接受交付" if accepted else "已交付，待审阅",
                detail="最终审阅请到原 Task 页面完成",
                idem_key=f"task:{task.id}:delivery",
                source_kind="inbox_tracking",
                source_proposal_id=tracking.source_proposal_id,
                task_id=task.id,
                status="done" if accepted else "open",
                now=now,
            )
        else:
            _work_item(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                kind="task_delivery",
                title=f"任务已{task.status}",
                detail="已停止自动推进，请到原 Task 页面查看真实原因",
                idem_key=f"task:{task.id}:terminal",
                source_kind="inbox_tracking",
                source_proposal_id=tracking.source_proposal_id,
                task_id=task.id,
                status="obsolete",
                now=now,
            )
    db.flush()
    return waiting


def list_advancements(
    db,
    identity_id: str,
    owner_user_id: str,
    task_id: str,
    cursor: str | None,
    limit: int,
) -> dict[str, Any]:
    tracking = db.scalar(
        select(InboxTracking).where(
            InboxTracking.identity_id == identity_id,
            InboxTracking.owner_user_id == owner_user_id,
            InboxTracking.task_id == task_id,
        )
    )
    if tracking is None:
        raise not_found("任务跟踪")
    rows = db.scalars(
        select(InboxAdvancement)
        .where(
            InboxAdvancement.identity_id == identity_id,
            InboxAdvancement.owner_user_id == owner_user_id,
            InboxAdvancement.task_id == task_id,
        )
        .order_by(InboxAdvancement.created_at.desc(), InboxAdvancement.id.desc())
    ).all()
    selected, next_cursor, last = page_rows(rows, cursor, limit)
    return {
        "task_id": task_id,
        "tracking": tracking_payload(tracking),
        "advancements": [advancement_payload(row) for row in selected],
        "next_cursor": next_cursor,
        "last_cursor": last,
    }


def advancement_payload(row: InboxAdvancement) -> dict[str, Any]:
    return {
        "advancement_id": row.id,
        "task_id": row.task_id,
        "request_id": row.request_id,
        "question_version": row.question_version,
        "action": row.action,
        "reason": row.reason,
        "evidence_refs": list(row.evidence_refs or []),
        "answer": row.answer,
        "policy_id": row.policy_id,
        "policy_version": row.policy_version,
        "status": row.status,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }


def reserve_advancement(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    task: Task,
    fixture: dict[str, Any],
    now: datetime,
) -> tuple[InboxAdvancement, dict[str, Any]] | None:
    """Reserve one question attempt and its daily budget before any CLI starts."""
    request_id = task.confirmation_request_id
    if not request_id:
        return None
    duplicate = db.scalar(
        select(InboxAdvancement).where(
            InboxAdvancement.identity_id == identity_id,
            InboxAdvancement.owner_user_id == owner_user_id,
            InboxAdvancement.task_id == task.id,
            InboxAdvancement.request_id == request_id,
        )
    )
    if duplicate is not None:
        return None
    distinct = db.scalar(
        select(func.count(func.distinct(InboxAdvancement.request_id))).where(
            InboxAdvancement.identity_id == identity_id,
            InboxAdvancement.owner_user_id == owner_user_id,
            InboxAdvancement.task_id == task.id,
        )
    )
    if int(distinct or 0) >= 2:
        return None
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_count = db.scalar(
        select(func.count(InboxAdvancement.id)).where(
            InboxAdvancement.identity_id == identity_id,
            InboxAdvancement.owner_user_id == owner_user_id,
            InboxAdvancement.created_at >= day_start,
        )
    )
    if int(day_count or 0) >= cfg.max_advancements_per_day:
        return None
    materials = dict(fixture.get("materials") or {})
    answer = str(fixture.get("answer_value") or "")
    evidence_refs = [f"{key}={value}" for key, value in sorted(materials.items())]
    idem = f"adv:{task.id}:{request_id}:{task.version}:{answer}"
    action = _action(
        db,
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        kind="clarification_answer",
        idempotency_key=idem,
        task_id=task.id,
        request_id=request_id,
        expected_version=int(task.confirmation_expected_version or task.version),
        policy_id=POLICY_ID,
        policy_version=POLICY_VERSION,
        status="pending",
        now=now,
    )
    row = InboxAdvancement(
        id=new_id(),
        identity_id=identity_id,
        owner_user_id=owner_user_id,
        task_id=task.id,
        request_id=request_id,
        question_version=int(task.version),
        question_fixture_id=str(fixture.get("question_fixture_id") or ""),
        action="answer",
        reason="registered_mock_clarification",
        evidence_refs=evidence_refs,
        answer=None,
        policy_id=POLICY_ID,
        policy_version=POLICY_VERSION,
        status="pending",
        action_id=action.id,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row, {
        "advancement_id": row.id,
        "action_id": action.id,
        "task_id": task.id,
        "request_id": request_id,
        "version": int(task.version),
        "expected_version": int(task.confirmation_expected_version or task.version),
        "question": task.confirmation_question or "",
        "question_fixture_id": str(fixture.get("question_fixture_id") or ""),
        "materials": materials,
        "answer_value": answer,
        "evidence_refs": evidence_refs,
    }


def complete_advancement(
    db,
    *,
    cfg: InboxConfig,
    identity_id: str,
    owner_user_id: str,
    advancement_id: str,
    action: str,
    reason: str,
    answer: str | None,
    evidence_refs: Sequence[str],
    now: datetime,
) -> dict[str, Any]:
    row = db.scalar(
        select(InboxAdvancement)
        .where(
            InboxAdvancement.id == advancement_id,
            InboxAdvancement.identity_id == identity_id,
            InboxAdvancement.owner_user_id == owner_user_id,
        )
        .with_for_update()
    )
    if row is None:
        raise not_found("推进记录")
    if row.status != "pending":
        return {"advancement_id": row.id, "status": row.status, "replayed": True}
    if action not in {"answer", "escalate"}:
        raise invalid("推进动作不正确", ["action"])
    action_row = db.get(InboxAction, row.action_id) if row.action_id else None
    if action == "escalate" or not answer:
        row.action = "escalate"
        row.reason = reason or "没有确定性依据，交回员工处理"
        row.status = "escalated"
        row.evidence_refs = list(evidence_refs)
        if action_row is not None:
            action_row.status = "escalated"
            action_row.updated_at = now
        _work_item(
            db,
            identity_id=identity_id,
            owner_user_id=owner_user_id,
            kind="advancement",
            title="需要你处理澄清问题",
            detail=row.reason,
            idem_key=f"advancement:{row.id}:escalated",
            source_kind="inbox_rule",
            task_id=row.task_id,
            request_id=row.request_id,
            waiting_reason=row.reason,
            status="open",
            now=now,
        )
    else:
        from ..tasks.storage import answer_confirmation_in

        expected_version = (
            int(action_row.expected_version) if action_row and action_row.expected_version is not None else int(row.question_version)
        )
        task = answer_confirmation_in(
            db,
            identity_id,
            row.task_id,
            row.request_id,
            expected_version,
            int(row.question_version),
            answer,
            now,
        )
        if task is None:
            row.status = "obsolete"
            row.reason = "human_or_version_conflict"
            if action_row is not None:
                action_row.status = "obsolete"
                action_row.error_code = "request_conflict"
                action_row.updated_at = now
            row.updated_at = now
            db.flush()
            return {"advancement_id": row.id, "status": "obsolete", "replayed": False}
        row.answer = answer
        row.evidence_refs = list(evidence_refs)
        row.status = "applied"
        if action_row is not None:
            action_row.status = "applied"
            action_row.target_id = task.id
            action_row.updated_at = now
        db.execute(
            update(InboxWorkItem)
            .where(
                InboxWorkItem.identity_id == identity_id,
                InboxWorkItem.owner_user_id == owner_user_id,
                InboxWorkItem.task_id == row.task_id,
                InboxWorkItem.request_id == row.request_id,
                InboxWorkItem.kind == "task_waiting",
            )
            .values(status="done", updated_at=now)
        )
        _work_item(
            db,
            identity_id=identity_id,
            owner_user_id=owner_user_id,
            kind="advancement",
            title="已按已确认资料代答",
            detail="确定性比对通过；依据见 evidence_refs",
            idem_key=f"advancement:{row.id}:applied",
            source_kind="inbox_rule",
            task_id=row.task_id,
            request_id=row.request_id,
            evidence_refs=evidence_refs,
            status="open",
            now=now,
        )
    row.updated_at = now
    db.flush()
    return {"advancement_id": row.id, "status": row.status, "replayed": False}


def recover_interrupted(
    db, identity_id: str, owner_user_id: str, now: datetime
) -> int:
    """Processing batches become interrupted; their events stay processing."""
    changed = db.execute(
        update(InboxBatch)
        .where(
            InboxBatch.identity_id == identity_id,
            InboxBatch.owner_user_id == owner_user_id,
            InboxBatch.status == "processing",
        )
        .values(status="interrupted", finished_at=now, error_code="service_interrupted", updated_at=now)
    ).rowcount
    db.execute(
        update(InboxBackgroundRun)
        .where(
            InboxBackgroundRun.identity_id == identity_id,
            InboxBackgroundRun.owner_user_id == owner_user_id,
            InboxBackgroundRun.status.in_(("pending", "running")),
        )
        .values(status="interrupted", error_code="service_interrupted", updated_at=now)
    )
    return int(changed)
