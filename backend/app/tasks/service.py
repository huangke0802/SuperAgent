"""TaskService: validation, the API's reads and writes, and the Watchdog.

The Watchdog never guesses why a run is quiet. It reads the database and acts on
two facts only: a run that outlived the total time limit, and a run that stopped
receiving Runtime events. Reminders, polling and heartbeats are not progress.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..chat.storage import iso
from ..db import session as db_session
from ..db.models import Task, utc_now
from ..runtime.manager import RuntimeManager
from .config import TaskConfig
from .errors import TaskError
from .files import read_preview, resolve_stored
from .storage import (
    REVIEW_STATUSES,
    TaskDraft,
    artifact_payload,
    artifact_row,
    artifacts_of,
    create_task,
    events_page,
    get_task,
    interrupt_run,
    list_tasks,
    list_item,
    mark_interrupted,
    parent_state,
    request_cancel,
    request_timeout,
    review_task,
    run_of_task,
    run_payload,
    running_rows,
    session_exists,
    task_payload,
    title_from_goal,
    warn_stall,
)
from .templates import list_templates, template_dir, valid_template_id
from .worker import Gate, Unconfirmed, Worker

logger = logging.getLogger("superagent.tasks")

MAX_ID_LENGTH = 64


def _invalid(loc: list[str], kind: str) -> TaskError:
    return TaskError(
        422,
        "VALIDATION_ERROR",
        "任务信息不完整或格式不正确",
        {"errors": [{"loc": loc, "type": kind}]},
    )


def _optional_id(value: object, loc: list[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_ID_LENGTH:
        raise _invalid(loc, "string_type" if not isinstance(value, str) else "too_long")
    return value.strip()


class TaskService:
    def __init__(
        self,
        cfg: TaskConfig,
        runtime: RuntimeManager,
        *,
        scan_seconds: float = 5.0,
        watchdog_enabled: bool = True,
        watchdog_interval_seconds: float = 30.0,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.cfg = cfg
        self.runtime = runtime
        self.clock = clock
        self.gate = Gate()
        self._scan_seconds = scan_seconds
        self._watchdog_enabled = watchdog_enabled
        self._watchdog_interval_seconds = watchdog_interval_seconds
        # Claimed tasks of this process; touched on the event loop only.
        self._active: dict[str, Any] = {}
        # Runs whose final state could not be saved: identifiers only.
        self._unconfirmed: dict[str, Unconfirmed] = {}
        # Resources whose end was never confirmed. Claiming stays paused until a
        # person has checked them.
        self._resource_flags: list[Unconfirmed] = []
        self._tasks: set[asyncio.Task[None]] = set()
        self._workers = [
            Worker(
                index,
                cfg,
                runtime,
                self._active,
                self.gate,
                clock,
                scan_seconds=scan_seconds,
                on_unconfirmed=self._pause_for,
            )
            for index in range(1, cfg.max_concurrency + 1)
        ]

    # ----- lifecycle -----------------------------------------------------

    async def start(self) -> dict[str, int] | None:
        """Mark runs left in flight by an earlier process; queued tasks are picked up as usual."""
        interrupted: dict[str, int] | None = None
        try:
            interrupted = await asyncio.to_thread(self._recover)
        except Exception as exc:  # noqa: BLE001 - report, but let the service start
            logger.error(
                "task startup recovery failed",
                extra={
                    "event_type": "task_recovery_failed",
                    "error_type": type(exc).__name__,
                    "error_category": "service_interrupted",
                },
            )
        for worker in self._workers:
            self._spawn(worker.run(), f"task-{worker.id}")
        if self._watchdog_enabled:
            self._spawn(self._watchdog(), "task-watchdog")
        return interrupted

    async def shutdown(self) -> None:
        """Stop scanning, ask this instance's runs to stop and wait briefly for the Workers.

        Final states are not written while closing: what was in flight stays as
        it is in the database and the next start reports it as interrupted. What
        could not be confirmed is cleaned up (or recorded) by the Runtime's close.
        """
        self.gate.closing = True
        for task_id in list(self._active):
            self._forward_stop(task_id)
        if self._tasks:
            _, pending = await asyncio.wait(
                list(self._tasks), timeout=self.cfg.stop_grace_seconds
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        self._active.clear()

    def _recover(self) -> dict[str, int]:
        with db_session.SessionLocal() as db, db.begin():
            return mark_interrupted(db, self.clock())

    def _spawn(self, coroutine: Any, name: str) -> None:
        task = asyncio.create_task(coroutine, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "task background task failed",
                extra={
                    "error_type": type(error).__name__,
                    "error_category": "internal_error",
                },
            )

    def wake(self) -> None:
        """A task was created. Only a hint: the periodic scan finds it anyway."""
        self.gate.wake()

    @property
    def paused(self) -> bool:
        return self.gate.paused

    def _pause_for(self, entry: Unconfirmed) -> None:
        """A final state could not be saved: keep its identifiers, claim nothing new."""
        self._unconfirmed[entry.task_id] = entry
        self.gate.paused = True
        logger.error(
            "task claiming paused: a final state is unconfirmed",
            extra={
                "task_id": entry.task_id,
                "run_id": entry.run_id,
                "event_type": "task_claiming_paused",
                "error_category": "final_state_unconfirmed",
            },
        )

    # ----- creation ------------------------------------------------------

    def templates(self) -> dict[str, Any]:
        return {"templates": list_templates(self.cfg.template_root)}

    def _criteria(self, value: object) -> tuple[str, ...]:
        """A list of non-blank lines, or one text split into its lines. May be empty."""
        if value is None:
            return ()
        if isinstance(value, str):
            items = value.splitlines()
        elif isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise _invalid(["acceptance_criteria"], "string_type")
            items = list(value)
        else:
            raise _invalid(["acceptance_criteria"], "list_type")
        criteria = tuple(dict.fromkeys(item.strip() for item in items if item.strip()))
        if sum(len(item.encode("utf-8")) for item in criteria) > self.cfg.max_acceptance_bytes:
            raise _invalid(["acceptance_criteria"], "too_long")
        return criteria

    def _prepare_draft(self, payload: object) -> TaskDraft:
        """Validate one create request. No database work happens here."""
        if not isinstance(payload, dict):
            raise _invalid(["body"], "dict_type")
        goal = payload.get("goal")
        if not isinstance(goal, str):
            raise _invalid(["goal"], "string_type")
        goal = goal.strip()
        if not goal:
            raise _invalid(["goal"], "blank")
        if len(goal.encode("utf-8")) > self.cfg.max_goal_bytes:
            raise _invalid(["goal"], "too_long")
        title_value = payload.get("title")
        if title_value is not None and not isinstance(title_value, str):
            raise _invalid(["title"], "string_type")
        title = (title_value or "").strip()
        if len(title) > self.cfg.max_title_chars:
            raise _invalid(["title"], "too_long")
        criteria = self._criteria(payload.get("acceptance_criteria"))
        template_id = _optional_id(payload.get("input_template_id"), ["input_template_id"])
        if template_id is not None and (
            not valid_template_id(template_id)
            or template_dir(self.cfg.template_root, template_id) is None
        ):
            raise TaskError(404, "INPUT_TEMPLATE_NOT_FOUND", "输入模板不存在")
        return TaskDraft(
            title=title or title_from_goal(goal, self.cfg.max_title_chars),
            goal=goal,
            acceptance_criteria=criteria,
            source_session_id=_optional_id(
                payload.get("source_session_id"), ["source_session_id"]
            ),
            input_template_id=template_id,
            parent_task_id=_optional_id(payload.get("parent_task_id"), ["parent_task_id"]),
        )

    @staticmethod
    def _created_payload(task: Task, criteria: tuple[str, ...]) -> dict[str, Any]:
        return {
            "task_id": task.id,
            "status": task.status,
            "created_at": iso(task.created_at),
            # The task was created; the employee is asked to add criteria.
            "acceptance_missing": not criteria,
        }

    def create_in(self, db, draft: TaskDraft) -> Task:  # noqa: ANN001
        """Insert one queued Task in the caller's transaction; never commit here.

        Automation uses this after re-reading its own locked row, so the trigger
        decision, the Task and the next run time share one atomic commit.
        """
        if draft.source_session_id and not session_exists(
            db, self.cfg.identity_id, draft.source_session_id
        ):
            raise TaskError(404, "SESSION_NOT_FOUND", "来源会话不存在")
        if draft.parent_task_id and parent_state(
            db, self.cfg.identity_id, draft.parent_task_id
        ) != "ok":
            raise TaskError(
                409, "PARENT_TASK_UNFINISHED", "父任务运行与清理结束后才能创建关联任务"
            )
        return create_task(db, self.cfg.identity_id, draft, self.clock())

    def create(self, payload: object) -> dict[str, Any]:
        draft = self._prepare_draft(payload)
        with db_session.SessionLocal() as db, db.begin():
            task = self.create_in(db, draft)
        return self._created_payload(task, draft.acceptance_criteria)

    # ----- reads ---------------------------------------------------------

    def listing(self) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return {"tasks": [list_item(task) for task in list_tasks(db, self.cfg.identity_id)]}

    def detail(self, task_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            task = get_task(db, self.cfg.identity_id, task_id)
            data = task_payload(task)
            run = run_of_task(db, task.id)
            data["run"] = run_payload(db, run) if run is not None else None
            return data

    def events(self, task_id: str, cursor: str | None, limit: int) -> dict[str, Any]:
        after = self._decode_cursor(task_id, cursor)
        with db_session.SessionLocal() as db:
            get_task(db, self.cfg.identity_id, task_id)
            items, next_sequence = events_page(db, task_id, after, limit)
        # `next_cursor` is null on the last page. `last_cursor` always points at
        # the last event we handed out, so a poller can resume from there.
        return {
            "events": items,
            "next_cursor": (
                self._encode_cursor(task_id, next_sequence)
                if next_sequence is not None
                else None
            ),
            "last_cursor": (
                self._encode_cursor(task_id, items[-1]["sequence"]) if items else None
            ),
        }

    @staticmethod
    def _encode_cursor(task_id: str, sequence: int) -> str:
        raw = f"{task_id}:{sequence}".encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    def _decode_cursor(self, task_id: str, cursor: str | None) -> int:
        """The cursor is bound to one task. Anything else is rejected, not guessed."""
        if cursor is None or cursor == "":
            return 0
        if len(cursor) > 128:
            raise _invalid(["cursor"], "invalid")
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
            owner, _, sequence = decoded.decode("utf-8").partition(":")
            value = int(sequence)
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise _invalid(["cursor"], "invalid") from None
        if owner != task_id or value < 0 or not sequence.isdigit():
            raise _invalid(["cursor"], "invalid")
        return value

    def artifacts(self, task_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            task = get_task(db, self.cfg.identity_id, task_id)
            return {
                "artifacts": [
                    artifact_payload(row, task.id) for row in artifacts_of(db, task.id)
                ]
            }

    def artifact_file(self, task_id: str, artifact_id: str) -> tuple[dict[str, Any], Any]:
        """Re-check ownership, path, size and symlinks at read time."""
        with db_session.SessionLocal() as db:
            task = get_task(db, self.cfg.identity_id, task_id)
            row = artifact_row(db, task.id, artifact_id)
            if row is None:
                raise TaskError(404, "ARTIFACT_NOT_FOUND", "文件不存在")
            payload = artifact_payload(row, task.id)
            size, storage_path = row.size_bytes, row.storage_path
        path = resolve_stored(self.cfg.artifact_root, storage_path, size)
        if path is None:
            raise TaskError(409, "ARTIFACT_UNAVAILABLE", "文件已不可用或未通过安全检查")
        return payload, path

    def artifact_preview(self, task_id: str, artifact_id: str) -> dict[str, Any]:
        payload, path = self.artifact_file(task_id, artifact_id)
        text, truncated, reason = read_preview(path, self.cfg.max_preview_bytes)
        return {
            "artifact_id": payload["artifact_id"],
            "name": payload["name"],
            "text": text,
            "truncated": truncated,
            "reason": reason,
        }

    # ----- cancel and review ---------------------------------------------

    def _cancel_row(self, task_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            return request_cancel(db, self.cfg.identity_id, task_id, self.clock())

    async def cancel(self, task_id: str) -> dict[str, Any]:
        """Register the stop, then forward it to the run of this task, if there is one."""
        result = await asyncio.to_thread(self._cancel_row, task_id)
        if result["accepted"] and result["status"] == "running":
            self._forward_stop(task_id)
        return result

    def _forward_stop(self, task_id: str) -> None:
        """Hand a registered stop to the Worker, or remember it until the handle exists."""
        active = self._active.get(task_id)
        if active is None:
            # No Worker of this process owns it; the Watchdog settles what is left.
            return
        if active.handle is None:
            # Not handed over yet: the Worker stops the handle the moment it arrives.
            active.cancel_pending = True
            return
        if active.stop_sent:
            return
        active.stop_sent = True
        self._spawn(active.handle.cancel(), f"task-stop-{task_id[:12]}")

    def review(self, task_id: str, payload: object) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise _invalid(["body"], "dict_type")
        status = payload.get("status")
        if status not in REVIEW_STATUSES:
            raise _invalid(["status"], "literal_error")
        comment = payload.get("comment")
        if comment is not None and not isinstance(comment, str):
            raise _invalid(["comment"], "string_type")
        comment = comment.strip() if comment else None
        if comment and len(comment.encode("utf-8")) > self.cfg.max_review_bytes:
            raise _invalid(["comment"], "too_long")
        with db_session.SessionLocal() as db, db.begin():
            task, _ = review_task(
                db, self.cfg.identity_id, task_id, status, comment or None, self.clock()
            )
            return {
                "task_id": task.id,
                "review_status": task.review_status,
                "reviewer": task.reviewer,
                "reviewed_at": iso(task.reviewed_at),
                "review_comment": task.review_comment,
            }

    # ----- Watchdog ------------------------------------------------------

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(self._watchdog_interval_seconds)
            if self.gate.closing:
                return
            try:
                await self._inspect()
                await self._settle_unconfirmed()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the next round simply reads again
                logger.error(
                    "task watchdog failed",
                    extra={
                        "event_type": "task_watchdog_error",
                        "error_type": type(exc).__name__,
                        "error_category": "internal_error",
                    },
                )

    def _running_rows(self) -> list[dict[str, Any]]:
        with db_session.SessionLocal() as db:
            return running_rows(db)

    async def _inspect(self) -> None:
        """One round over every in-flight task. Nothing here explains *why*."""
        now = self.clock()
        for row in await asyncio.to_thread(self._running_rows):
            try:
                await self._inspect_one(row, now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one task must not block the others
                logger.error(
                    "task watchdog check failed",
                    extra={
                        "task_id": row.get("task_id"),
                        "error_type": type(exc).__name__,
                        "error_category": "internal_error",
                    },
                )

    async def _inspect_one(self, row: dict[str, Any], now: datetime) -> None:
        task_id = row["task_id"]
        if task_id in self._unconfirmed:
            return  # the settler owns it
        started = row["run_created_at"]
        elapsed = (now - started).total_seconds()
        active = self._active.get(task_id)
        if not row["stop_requested"]:
            idle_since = row["last_activity_at"] or started
            idle = int((now - idle_since).total_seconds())
            if idle > self.cfg.stall_seconds:
                saved = await asyncio.to_thread(self._warn_stall, task_id, now, idle)
                if saved:
                    logger.warning(
                        "task watchdog reminded: no recent output",
                        extra={
                            "task_id": task_id,
                            "event_type": "task_watchdog",
                            "category": "no_recent_output",
                            "idle_seconds": idle,
                        },
                    )
        if not row["timeout_requested"] and elapsed >= self.cfg.timeout_seconds:
            requested = await asyncio.to_thread(self._request_timeout, task_id, now)
            if requested:
                logger.warning(
                    "task watchdog requested a stop: time limit reached",
                    extra={
                        "task_id": task_id,
                        "event_type": "task_watchdog",
                        "category": "timed_out",
                        "elapsed_seconds": int(elapsed),
                    },
                )
                self._forward_stop(task_id)
            return
        if active is None and elapsed > self.cfg.stop_grace_seconds:
            # No Worker of this process owns the run and none will: nothing can
            # confirm how it ended. The stop that was asked for stays unconfirmed.
            code = "stop_unconfirmed" if row["stop_requested"] else "handle_lost"
            await asyncio.to_thread(self._interrupt, task_id, row["run_id"], code, now)
            logger.error(
                "task watchdog marked a run interrupted",
                extra={
                    "task_id": task_id,
                    "run_id": row["run_id"],
                    "event_type": "task_watchdog",
                    "error_category": code,
                },
            )

    def _warn_stall(self, task_id: str, now: datetime, idle: int) -> int:
        with db_session.SessionLocal() as db, db.begin():
            return warn_stall(db, task_id, now, idle, int(self.cfg.stall_seconds))

    def _request_timeout(self, task_id: str, now: datetime) -> bool:
        with db_session.SessionLocal() as db, db.begin():
            return request_timeout(db, task_id, now)

    def _interrupt(self, task_id: str, run_id: str, code: str, now: datetime) -> None:
        with db_session.SessionLocal() as db, db.begin():
            interrupt_run(db, task_id, run_id, code, now)

    async def _settle_unconfirmed(self) -> None:
        """Once the database answers again, the affected runs are recorded as interrupted."""
        if not self._unconfirmed:
            return
        now = self.clock()
        try:
            done = await asyncio.to_thread(self._settle_rows, list(self._unconfirmed.values()), now)
        except Exception as exc:  # noqa: BLE001 - still down: the next round tries again
            logger.error(
                "task unconfirmed runs could not be settled",
                extra={
                    "event_type": "task_settle_failed",
                    "error_type": type(exc).__name__,
                    "error_category": "save_failed",
                    "count": len(self._unconfirmed),
                },
            )
            return
        for task_id in done:
            entry = self._unconfirmed.pop(task_id, None)
            if entry is not None and not entry.cleanup_confirmed:
                # The resource may still exist. Claiming stays paused until a person checks.
                self._resource_flags.append(entry)
                logger.error(
                    "task resource cleanup unconfirmed: claiming stays paused",
                    extra={
                        "task_id": entry.task_id,
                        "run_id": entry.run_id,
                        "event_type": "task_resource_unconfirmed",
                        "error_category": "cleanup_unconfirmed",
                    },
                )
        if not self._unconfirmed and not self._resource_flags and self.gate.paused:
            self.gate.paused = False
            self.gate.wake()
            logger.info(
                "task claiming resumed",
                extra={"event_type": "task_claiming_resumed"},
            )

    def _settle_rows(self, entries: list[Unconfirmed], now: datetime) -> list[str]:
        done: list[str] = []
        with db_session.SessionLocal() as db, db.begin():
            for entry in entries:
                code = "final_state_unconfirmed" if entry.cleanup_confirmed else "cleanup_unconfirmed"
                interrupt_run(
                    db,
                    entry.task_id,
                    entry.run_id,
                    code,
                    now,
                    cleanup_confirmed=entry.cleanup_confirmed,
                    resource_ref=entry.resource_ref,
                )
                done.append(entry.task_id)
        return done


__all__ = ["TaskService"]
