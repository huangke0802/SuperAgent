"""Automation service: time rules, scanning and short firing transactions."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..auth.context import current_identity
from ..db import session as db_session
from ..tasks.service import TaskService
from ..tasks.storage import (
    RUN_ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    TaskDraft,
    run_of_task,
)
from ..tasks.templates import template_dir, valid_template_id
from .config import RUNS_PAGE_MAX, AutomationConfig
from .errors import AutomationError
from .schedule import MAX_UPCOMING, Rule, preview_points, validate_rule
from .storage import (
    RECENT_RUNS,
    AutomationDraft,
    automation_payload,
    create_automation,
    create_run,
    due_ids,
    get_automation,
    get_run,
    identity_of,
    last_created_run,
    list_automations,
    list_item,
    run_for_point,
    run_payload,
    runs_page,
    task_of,
    task_status,
)

logger = logging.getLogger("superagent.automation")


@dataclass(frozen=True)
class _Prepared:
    name: str
    goal: str
    criteria: tuple[str, ...]
    template_id: str | None
    type: str
    timezone: str
    run_at: datetime | None
    cron: str | None
    next_run_at: datetime | None
    points: list[dict[str, str]]


class AutomationService:
    def __init__(
        self,
        cfg: AutomationConfig,
        task_service: TaskService,
        *,
        scan_seconds: float = 30.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.cfg = cfg
        self.task_service = task_service
        # Resolve through the TaskService every time so a test's injected clock
        # governs both the scanner and the Workers.
        self.clock = clock or (lambda: task_service.clock())
        self._scan_seconds = scan_seconds
        self._closing = False
        self._tasks: set[asyncio.Task[None]] = set()

    # ----- lifecycle -----------------------------------------------------

    async def start(self) -> None:
        self._closing = False
        task = asyncio.create_task(self._scanner(), name="automation-scanner")
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    async def shutdown(self) -> None:
        self._closing = True
        if not self._tasks:
            return
        _, pending = await asyncio.wait(
            list(self._tasks), timeout=self.task_service.cfg.stop_grace_seconds
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "automation background task failed",
                extra={"error_type": type(error).__name__, "error_category": "internal_error"},
            )

    async def _scanner(self) -> None:
        # Start immediately; a lost wake-up is irrelevant because this repeats.
        await self.scan_once()
        while True:
            await asyncio.sleep(self._scan_seconds)
            if self._closing:
                return
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one bad round must not stop the scanner
                logger.error(
                    "automation scan failed",
                    extra={
                        "event_type": "automation_scan_error",
                        "error_type": type(exc).__name__,
                        "error_category": "internal_error",
                    },
                )

    async def scan_once(self) -> int:
        now = self.clock()
        ids = await asyncio.to_thread(self._due_ids, now)
        created = 0
        for automation_id in ids:
            try:
                identity = await asyncio.to_thread(self._identity_of, automation_id)
                if identity is None:
                    continue
                # The scanner has no ambient request identity. Bind this firing
                # to its owner so the created Task uses the right scope.
                token = current_identity.set(identity)
                try:
                    fired = await asyncio.to_thread(self._fire, automation_id, now)
                finally:
                    current_identity.reset(token)
                if fired:
                    created += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one plan must not block the others
                logger.error(
                    "automation firing failed",
                    extra={
                        "event_type": "automation_fire_error",
                        "automation_id": automation_id,
                        "error_type": type(exc).__name__,
                        "error_category": "internal_error",
                    },
                )
        return created

    def _due_ids(self, now: datetime) -> list[str]:
        with db_session.SessionLocal() as db:
            return due_ids(db, now, self.cfg.scan_batch)

    def _identity_of(self, automation_id: str) -> str | None:
        with db_session.SessionLocal() as db:
            return identity_of(db, automation_id)

    def _fire(self, automation_id: str, now: datetime) -> bool:
        """Process one due point. Task, decision and next time commit together."""
        created = False
        with db_session.SessionLocal() as db, db.begin():
            automation = get_automation(
                db, self.cfg.identity_id, automation_id, for_update=True
            )
            scheduled = automation.next_run_at
            if (
                not automation.enabled
                or scheduled is None
                or scheduled > now
            ):
                return False
            if run_for_point(db, automation.id, scheduled) is not None:
                # Already decided. Do not create a second Task; just move on.
                self._advance(db, automation, now)
                return False
            self._check_template(automation.input_template_id)
            allowed, reason, blocking_run_id = self._overlap_decision(db, automation)
            task_id = None
            if allowed:
                draft = TaskDraft(
                    title=automation.name,
                    goal=automation.goal,
                    acceptance_criteria=tuple(automation.acceptance_criteria or []),
                    input_template_id=automation.input_template_id,
                )
                task = self.task_service.create_in(db, draft)
                task_id = task.id
                created = True
            create_run(
                db,
                automation,
                scheduled_at=scheduled,
                fired_at=now,
                result="created" if allowed else "skipped",
                task_id=task_id,
                reason=None if allowed else reason,
                now=now,
                blocking_run_id=None if allowed else blocking_run_id,
            )
            self._advance(db, automation, now)
        if created:
            # Only after the commit: the Worker cannot see an uncommitted Task.
            self.task_service.wake()
        return created

    def _check_template(self, template_id: str | None) -> None:
        if template_id is None:
            return
        if not valid_template_id(template_id) or template_dir(
            self.cfg.template_root, template_id
        ) is None:
            raise AutomationError(422, "INPUT_TEMPLATE_INVALID", "输入模板已失效")

    def _overlap_decision(
        self, db, automation  # noqa: ANN001
    ) -> tuple[bool, str | None, str | None]:
        last = last_created_run(db, automation.id)
        if last is None:
            return True, None, None
        task = task_of(db, self.cfg.identity_id, str(last.task_id))
        if task is None:
            return False, "上次关联任务不存在，请人工核查后再继续", None
        if task.status in ("queued", "running"):
            return False, "上次任务尚未结束（含停止中），本次跳过", None
        if task.status == "interrupted":
            if last.overlap_resolved_at is None:
                return (
                    False,
                    "上次任务处于 interrupted，尚未核查解除，本次跳过",
                    last.id,
                )
            return True, None, None
        if task.status in TERMINAL_STATUSES:
            return True, None, None
        return False, "上次任务状态未知，本次跳过", None

    def _advance(self, db, automation, now: datetime) -> None:  # noqa: ANN001
        if automation.type == "once":
            automation.enabled = False
            automation.next_run_at = None
        elif automation.type == "recurring":
            next_point = validate_rule(self._rule_of(automation), now)
            automation.next_run_at = next_point
        else:  # pragma: no cover - protected on write
            raise AutomationError(422, "VALIDATION_ERROR", "时间规则类型不支持")
        automation.updated_at = now

    @staticmethod
    def _rule_of(automation) -> Rule:  # noqa: ANN001
        return Rule(
            type=automation.type,
            timezone=automation.timezone,
            run_at=automation.run_at,
            cron=automation.cron,
        )

    # ----- validation ----------------------------------------------------

    @staticmethod
    def _invalid(loc: list[str], kind: str) -> AutomationError:
        return AutomationError(
            422,
            "VALIDATION_ERROR",
            "自动化信息不完整或格式不正确",
            {"errors": [{"loc": loc, "type": kind}]},
        )

    def _text(
        self,
        value: object,
        loc: list[str],
        *,
        max_chars: int | None = None,
        max_bytes: int | None = None,
    ) -> str:
        if not isinstance(value, str):
            raise self._invalid(loc, "string_type")
        text = value.strip()
        if not text:
            raise self._invalid(loc, "blank")
        if max_chars is not None and len(text) > max_chars:
            raise self._invalid(loc, "too_long")
        if max_bytes is not None and len(text.encode("utf-8")) > max_bytes:
            raise self._invalid(loc, "too_long")
        return text

    def _criteria(self, value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            items = value.splitlines()
        elif isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise self._invalid(["acceptance_criteria"], "string_type")
            items = list(value)
        else:
            raise self._invalid(["acceptance_criteria"], "list_type")
        criteria = tuple(dict.fromkeys(item.strip() for item in items if item.strip()))
        if sum(len(item.encode("utf-8")) for item in criteria) > self.cfg.max_acceptance_bytes:
            raise self._invalid(["acceptance_criteria"], "too_long")
        return criteria

    def _template(self, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 64:
            raise self._invalid(["input_template_id"], "string_type")
        template_id = value.strip()
        if not valid_template_id(template_id) or template_dir(
            self.cfg.template_root, template_id
        ) is None:
            raise AutomationError(404, "INPUT_TEMPLATE_NOT_FOUND", "输入模板不存在")
        return template_id

    def _prepare(self, payload: object, now: datetime, *, preview_only: bool = False) -> _Prepared:
        from .schedule import parse_cron, parse_once, parse_timezone

        if not isinstance(payload, dict):
            raise self._invalid(["body"], "dict_type")
        plan_type = payload.get("type")
        if plan_type not in ("once", "recurring"):
            raise self._invalid(["type"], "literal_error")
        timezone_name, zone = parse_timezone(payload.get("timezone"))
        run_value = payload.get("run_at")
        cron_value = payload.get("cron")
        if plan_type == "once":
            if cron_value is not None:
                raise self._invalid(["cron"], "unexpected")
            run_at = parse_once(run_value, zone, now)
            cron = None
        else:
            if run_value is not None:
                raise self._invalid(["run_at"], "unexpected")
            parse_cron(cron_value)
            run_at = None
            cron = str(cron_value).strip()
        rule = Rule(
            type=plan_type,
            timezone=timezone_name,
            run_at=run_at,
            cron=cron,
        )
        points = preview_points(rule, now, MAX_UPCOMING)
        if plan_type == "recurring" and not points:
            raise AutomationError(422, "SCHEDULE_EXHAUSTED", "五年内找不到下一个有效计划点")
        next_run_at = None
        if points:
            next_run_at = datetime.fromisoformat(points[0]["utc"].replace("Z", "+00:00")).replace(
                tzinfo=None
            )
        if preview_only:
            return _Prepared(
                name="",
                goal="",
                criteria=(),
                template_id=None,
                type=plan_type,
                timezone=timezone_name,
                run_at=run_at,
                cron=cron,
                next_run_at=next_run_at,
                points=points,
            )
        name = self._text(
            payload.get("name"), ["name"], max_chars=self.cfg.max_name_chars
        )
        goal = self._text(payload.get("goal"), ["goal"], max_bytes=self.cfg.max_goal_bytes)
        return _Prepared(
            name=name,
            goal=goal,
            criteria=self._criteria(payload.get("acceptance_criteria")),
            template_id=self._template(payload.get("input_template_id")),
            type=plan_type,
            timezone=timezone_name,
            run_at=run_at,
            cron=cron,
            next_run_at=next_run_at,
            points=points,
        )

    # ----- API -----------------------------------------------------------

    def preview(self, payload: object) -> dict[str, Any]:
        now = self.clock()
        prepared = self._prepare(payload, now, preview_only=True)
        return {"timezone": prepared.timezone, "upcoming": prepared.points}

    def create(self, payload: object) -> dict[str, Any]:
        now = self.clock()
        prepared = self._prepare(payload, now)
        with db_session.SessionLocal() as db, db.begin():
            row = create_automation(
                db,
                self.cfg.identity_id,
                AutomationDraft(
                    name=prepared.name,
                    goal=prepared.goal,
                    acceptance_criteria=prepared.criteria,
                    input_template_id=prepared.template_id,
                    type=prepared.type,
                    timezone=prepared.timezone,
                    run_at=prepared.run_at,
                    cron=prepared.cron,
                    next_run_at=prepared.next_run_at,
                ),
                now,
            )
            return automation_payload(row)

    def listing(self) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            rows = list_automations(db, self.cfg.identity_id)
            return {"automations": [list_item(row) for row in rows]}

    def detail(self, automation_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            row = get_automation(db, self.cfg.identity_id, automation_id)
            data = automation_payload(row)
            data["upcoming"] = preview_points(self._rule_of(row), self.clock(), MAX_UPCOMING)
            recent, _ = runs_page(db, row.id, None, RECENT_RUNS)
            data["recent_runs"] = [
                run_payload(item, task_status(db, self.cfg.identity_id, item.task_id))
                for item in recent
            ]
            return data

    def update(self, automation_id: str, payload: object) -> dict[str, Any]:
        now = self.clock()
        prepared = self._prepare(payload, now)
        with db_session.SessionLocal() as db, db.begin():
            row = get_automation(db, self.cfg.identity_id, automation_id, for_update=True)
            signature = (row.type, row.timezone, row.run_at, row.cron)
            next_signature = (prepared.type, prepared.timezone, prepared.run_at, prepared.cron)
            row.name = prepared.name
            row.goal = prepared.goal
            row.acceptance_criteria = list(prepared.criteria)
            row.input_template_id = prepared.template_id
            row.type = prepared.type
            row.timezone = prepared.timezone
            row.run_at = prepared.run_at
            row.cron = prepared.cron
            if signature != next_signature:
                row.next_run_at = prepared.next_run_at
            row.revision += 1
            row.updated_at = now
            return automation_payload(row)

    def enable(self, automation_id: str) -> dict[str, Any]:
        now = self.clock()
        with db_session.SessionLocal() as db, db.begin():
            row = get_automation(db, self.cfg.identity_id, automation_id, for_update=True)
            if row.enabled:
                return automation_payload(row)
            next_run_at = row.next_run_at
            if row.type == "once":
                if next_run_at is None or next_run_at <= now:
                    raise AutomationError(
                        409, "TIME_REQUIRED", "一次性计划需先设置新的未来时间"
                    )
            else:
                # Enabling a recurring plan always advances from the enable moment;
                # it never resumes a point from before the pause.
                next_run_at = validate_rule(self._rule_of(row), now)
            row.enabled = True
            row.next_run_at = next_run_at
            row.revision += 1
            row.updated_at = now
            return automation_payload(row)

    def disable(self, automation_id: str) -> dict[str, Any]:
        now = self.clock()
        with db_session.SessionLocal() as db, db.begin():
            row = get_automation(db, self.cfg.identity_id, automation_id, for_update=True)
            if not row.enabled:
                return automation_payload(row)
            row.enabled = False
            row.next_run_at = None
            row.revision += 1
            row.updated_at = now
            return automation_payload(row)

    @staticmethod
    def _encode_cursor(automation_id: str, run_id: str) -> str:
        raw = f"{automation_id}:{run_id}".encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    def _decode_cursor(self, automation_id: str, cursor: str | None) -> str | None:
        if cursor is None or cursor == "":
            return None
        if len(cursor) > 256:
            raise self._invalid(["cursor"], "invalid")
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
            owner, _, run_id = decoded.decode("utf-8").partition(":")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise self._invalid(["cursor"], "invalid") from None
        if owner != automation_id or not run_id:
            raise self._invalid(["cursor"], "invalid")
        return run_id

    def runs(self, automation_id: str, cursor: str | None, limit: int) -> dict[str, Any]:
        if limit < 1 or limit > RUNS_PAGE_MAX:
            raise self._invalid(["limit"], "out_of_range")
        run_cursor = self._decode_cursor(automation_id, cursor)
        with db_session.SessionLocal() as db:
            get_automation(db, self.cfg.identity_id, automation_id)
            rows, next_cursor = runs_page(db, automation_id, run_cursor, limit)
            return {
                "runs": [
                    run_payload(row, task_status(db, self.cfg.identity_id, row.task_id))
                    for row in rows
                ],
                "next_cursor": (
                    self._encode_cursor(automation_id, next_cursor) if next_cursor else None
                ),
            }

    def resolve_overlap(
        self, automation_id: str, run_id: str, payload: object
    ) -> dict[str, Any]:
        if not isinstance(payload, dict) or payload.get("confirmed_stopped") is not True:
            raise self._invalid(["confirmed_stopped"], "literal_error")
        note_value = payload.get("resolution_note")
        if not isinstance(note_value, str):
            raise self._invalid(["resolution_note"], "string_type")
        note = note_value.strip()
        if not note or len(note) > self.cfg.max_review_note_chars:
            raise self._invalid(["resolution_note"], "blank" if not note else "too_long")
        now = self.clock()
        with db_session.SessionLocal() as db, db.begin():
            automation = get_automation(
                db, self.cfg.identity_id, automation_id, for_update=True
            )
            run = get_run(db, automation.id, run_id, for_update=True)
            if run is None:
                raise AutomationError(404, "AUTOMATION_RUN_NOT_FOUND", "触发记录不存在")
            if run.overlap_resolved_at is not None:
                return run_payload(
                    run, task_status(db, self.cfg.identity_id, run.task_id)
                )
            if not run.task_id:
                raise AutomationError(409, "OVERLAP_NOT_RESOLVABLE", "该记录没有关联任务")
            task = task_of(db, self.cfg.identity_id, run.task_id)
            if task is None or task.status != "interrupted":
                raise AutomationError(409, "OVERLAP_NOT_RESOLVABLE", "只有中断的旧任务可核查解除")
            execution = run_of_task(db, task.id)
            if execution is not None and execution.status in RUN_ACTIVE_STATUSES:
                raise AutomationError(409, "OVERLAP_NOT_RESOLVABLE", "旧运行仍在停止确认中")
            run.overlap_resolved_at = now
            run.resolved_by = self.cfg.identity_id
            run.resolution_note = note
            return run_payload(run, task_status(db, self.cfg.identity_id, run.task_id))
