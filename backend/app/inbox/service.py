"""Inbox application service: receive, filter, batch, analyze and track.

The service never starts a second task engine. Analysis and advancement use the
shared Runtime; task creation goes through ``TaskService.create_in``; task
clarifications are consumed through the Task storage compatibility helper.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, update

from ..admission.contracts import (
    AdmissionBlocked,
    AdmissionDecision,
    AdmissionRequest,
    RunKind,
)
from ..admission.service import AdmissionService
from ..chat.usage import UsageTotal, aggregate_usage
from ..db import session as db_session
from ..db.models import (
    InboxBatch,
    InboxProposal,
    InboxSource,
    InboxBackgroundRun,
    InboxSource,
    Task,
    TaskDraftRecord,
    utc_now,
)
from ..runtime.contracts import FinalStatus, RunRequest, Usage
from ..runtime.manager import RunHandle
from ..tasks.service import TaskService
from . import storage
from .config import (
    AUTO_RULE_ID,
    AUTO_RULE_VERSION,
    POLICY_ID,
    POLICY_VERSION,
    InboxConfig,
)
from .errors import InboxError, conflict, invalid, not_found

logger = logging.getLogger("superagent.inbox")

_WRITE_KEYS = frozenset({"fixture_id", "external_event_id", "text"})
_TOP_KEYS = frozenset({"batch_id", "summary", "proposals"})
_COMMON_KEYS = frozenset({"proposal_key", "disposition", "source_event_ids", "explanation"})
_BRANCH_KEYS = {
    "ignore": frozenset(),
    "summary": frozenset(),
    "notify": frozenset({"title"}),
    "human_todo": frozenset({"title", "detail"}),
    "existing_task": frozenset({"existing_task_id"}),
    "task_candidate": frozenset({"title", "goal", "acceptance_criteria"}),
}


def _normalize_answer(value: str) -> str:
    return " ".join(str(value).split())


class InboxService:
    def __init__(
        self,
        cfg: InboxConfig,
        runtime: Any,
        tasks: TaskService,
        *,
        clock: Callable[[], datetime] = utc_now,
        admission: AdmissionService | None = None,
    ) -> None:
        self.cfg = cfg
        self.runtime = runtime
        self.tasks = tasks
        self.clock = clock
        self.admission = admission or AdmissionService()
        self._background = asyncio.Semaphore(1)
        self._total = asyncio.Semaphore(4)
        self._jobs: set[asyncio.Task[None]] = set()
        self._closing = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()

    # ----- lifecycle -----------------------------------------------------

    async def start(self) -> None:
        self._closing = False
        self._loop = asyncio.get_running_loop()
        self._spawn(self._scan_loop(), "inbox-scan")
        self._spawn(self._tracking_loop(), "inbox-tracking")

    async def shutdown(self) -> None:
        self._closing = True
        for job in list(self._jobs):
            job.cancel()
        if self._jobs:
            await asyncio.gather(*self._jobs, return_exceptions=True)
        self._jobs.clear()

    def _spawn(self, coroutine: Any, name: str) -> None:
        job = asyncio.create_task(coroutine, name=name)
        self._jobs.add(job)
        job.add_done_callback(self._job_done)

    def _job_done(self, job: asyncio.Task[None]) -> None:
        self._jobs.discard(job)
        if job.cancelled():
            return
        error = job.exception()
        if error is not None:
            logger.warning(
                "inbox background loop failed",
                extra={"error_type": type(error).__name__, "error_category": "internal_error"},
            )

    def wake(self) -> None:
        """A P0 message wakes the scan; a lost wake is covered by the interval."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    async def _scan_loop(self) -> None:
        while not self._closing:
            try:
                await asyncio.to_thread(self.scan_all)
            except Exception:  # noqa: BLE001 - next scan reads the database again
                logger.warning("inbox scan failed", extra={"error_category": "internal_error"})
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.cfg.scan_seconds)
            except asyncio.TimeoutError:
                pass

    async def _tracking_loop(self) -> None:
        while not self._closing:
            try:
                await self.sync_all_tracking()
            except Exception:  # noqa: BLE001 - next scan reads committed state again
                logger.warning("inbox tracking failed", extra={"error_category": "internal_error"})
            await asyncio.sleep(self.cfg.track_seconds)

    def recover(self, identity_id: str, owner_user_id: str) -> int:
        with db_session.SessionLocal() as db, db.begin():
            return storage.recover_interrupted(db, identity_id, owner_user_id, self.clock())

    # ----- reception -----------------------------------------------------

    def inject_mock_event(
        self, identity_id: str, owner_user_id: str, payload: object
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise invalid("请求体必须是对象")
        unknown = set(payload) - _WRITE_KEYS
        if unknown:
            # owner/source/priority/urgent are never accepted from a request.
            raise invalid("请求包含不允许的字段", sorted(unknown))
        fixture_id = payload.get("fixture_id")
        if not isinstance(fixture_id, str) or not fixture_id:
            raise invalid("fixture_id 不能为空", ["fixture_id"])
        now = self.clock()
        with db_session.SessionLocal() as db, db.begin():
            source = storage.ensure_source(db, self.cfg, identity_id, owner_user_id)
            row, duplicate = storage.insert_event(
                db,
                cfg=self.cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                source=source,
                fixture_id=fixture_id,
                external_event_id=str(payload.get("external_event_id") or ""),
                text=payload.get("text"),
                now=now,
            )
            result = {
                "event_id": row.id,
                "duplicate": duplicate,
                "priority": row.priority,
                "triage_reason": row.triage_reason,
                "status": row.status,
                "received_at": storage.iso(row.received_at),
            }
        if row.priority == "P0":
            self.wake()
        return result

    def events(
        self, identity_id: str, owner_user_id: str, cursor: str | None, limit: int
    ) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return storage.list_events(db, identity_id, owner_user_id, cursor, limit)

    # ----- batching and analysis -----------------------------------------

    def scan_all(self) -> list[str]:
        """Scan every server-registered source in this single instance."""
        results: list[str] = []
        with db_session.SessionLocal() as db:
            sources = db.scalars(
                select(InboxSource).where(InboxSource.enabled.is_(True))
            ).all()
        for source in sources:
            try:
                batch = self.scan_once(source.identity_id, source.owner_user_id)
            except InboxError:
                continue
            if batch is not None:
                results.append(batch.id)
        return results

    def scan_once(self, identity_id: str, owner_user_id: str) -> InboxBatch | None:
        with db_session.SessionLocal() as db, db.begin():
            batch = storage.claim_batch(db, self.cfg, identity_id, owner_user_id, self.clock())
            if batch is None:
                return None
            batch_id = batch.id
            if batch.error_code == "input_too_large":
                return batch
            with db.begin_nested():
                storage.create_run(
                    db,
                    cfg=self.cfg,
                    identity_id=identity_id,
                    owner_user_id=owner_user_id,
                    purpose="inbox_analysis",
                    batch_id=batch_id,
                    action_id=None,
                    attempt_no=int(batch.active_attempt),
                    now=self.clock(),
                )
        self._spawn(self._run_batch(identity_id, owner_user_id, batch_id), f"inbox-batch-{batch_id[:8]}")
        return batch

    def retry(
        self,
        identity_id: str,
        owner_user_id: str,
        batch_id: str,
        *,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            batch = storage.retry_batch(
                db,
                cfg=self.cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                batch_id=batch_id,
                confirmed=confirmed,
                now=self.clock(),
            )
            batch_id = batch.id
            attempt_no = int(batch.active_attempt)
            storage.create_run(
                db,
                cfg=self.cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                purpose="inbox_analysis",
                batch_id=batch_id,
                action_id=None,
                attempt_no=attempt_no,
                now=self.clock(),
            )
            detail = storage.batch_detail(db, identity_id, owner_user_id, batch_id)
        self._spawn(self._run_batch(identity_id, owner_user_id, batch_id), f"inbox-retry-{batch_id[:8]}")
        detail["accepted"] = True
        return detail

    def batch(self, identity_id: str, owner_user_id: str, batch_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return storage.batch_detail(db, identity_id, owner_user_id, batch_id)

    def _assert_runtime_supported(self) -> None:
        if self.cfg.adapter != "mock" or self.cfg.environment not in {"local", "docker"}:
            raise InboxError(
                422,
                "UNSUPPORTED_PURPOSE",
                "后台用途需要受控 Mock Runtime；真实适配器未验证只读能力，不能使用",
            )

    def _admission_request(
        self,
        *,
        identity_id: str,
        owner_user_id: str,
        run_kind: RunKind,
        platform_run_id: str,
        text: str,
        request_id: str,
    ) -> tuple[AdmissionRequest, Any]:
        principal = self.admission.principal_for(identity_id, user_id=owner_user_id)
        return (
            AdmissionRequest(
                principal=principal,
                run_kind=run_kind,
                platform_run_id=platform_run_id,
                text=text,
                task_type=run_kind.value,
                requested_model=self.cfg.model_id,
                request_id=request_id,
            ),
            principal,
        )

    @staticmethod
    def _mark_admission_blocked(
        identity_id: str,
        owner_user_id: str,
        batch_id: str,
        run_id: str,
        exc: AdmissionBlocked,
    ) -> None:
        """Record why a run did not start without consuming an attempt."""
        reason = exc.blocked_reason or "admission_blocked"
        with db_session.SessionLocal() as db, db.begin():
            db.execute(
                update(InboxBatch)
                .where(
                    InboxBatch.id == batch_id,
                    InboxBatch.identity_id == identity_id,
                    InboxBatch.owner_user_id == owner_user_id,
                )
                .values(
                    error_code=reason,
                    error_message="运行准入未通过，未启动 CLI",
                )
            )
            db.execute(
                update(InboxBackgroundRun)
                .where(
                    InboxBackgroundRun.id == run_id,
                    InboxBackgroundRun.identity_id == identity_id,
                    InboxBackgroundRun.owner_user_id == owner_user_id,
                )
                .values(error_code="admission_blocked")
            )

    @staticmethod
    def _mark_advancement_blocked(
        identity_id: str,
        owner_user_id: str,
        run_id: str,
        exc: AdmissionBlocked,
    ) -> None:
        """Keep the advancement pending; only its unused Run records the block."""
        reason = exc.blocked_reason or "admission_blocked"
        with db_session.SessionLocal() as db, db.begin():
            db.execute(
                update(InboxBackgroundRun)
                .where(
                    InboxBackgroundRun.id == run_id,
                    InboxBackgroundRun.identity_id == identity_id,
                    InboxBackgroundRun.owner_user_id == owner_user_id,
                )
                .values(error_code=reason)
            )

    def _finalize_admission(
        self,
        decision: AdmissionDecision | None,
        principal: Any,
        usage: UsageTotal,
        *,
        status: str,
        error_code: str | None,
        request_id: str,
    ) -> None:
        if decision is None or decision.reservation is None:
            return
        try:
            self.admission.finalize_decision(
                decision,
                principal,
                usage,
                status=status,
                error_code=error_code,
                request_id=request_id,
            )
        except AdmissionBlocked as exc:
            logger.warning(
                "inbox admission finalization failed",
                extra={"error_code": exc.code, "error_category": "admission_blocked"},
            )
        except Exception as exc:  # noqa: BLE001 - the run's own result is already saved
            logger.warning(
                "inbox admission finalization failed",
                extra={"error_type": type(exc).__name__},
            )

    async def _run_batch(
        self, identity_id: str, owner_user_id: str, batch_id: str
    ) -> None:
        """Run the fixed input through the shared Runtime, then save facts."""
        run_id: str | None = None
        attempt_no = 0
        admission_decision: AdmissionDecision | None = None
        admission_principal: Any = None
        try:
            self._assert_runtime_supported()
            with db_session.SessionLocal() as db:
                batch = db.scalar(
                    select(InboxBatch).where(
                        InboxBatch.id == batch_id,
                        InboxBatch.identity_id == identity_id,
                        InboxBatch.owner_user_id == owner_user_id,
                    )
                )
                if batch is None:
                    return
                attempt_no = int(batch.active_attempt)
                run = db.scalar(
                    select(InboxBackgroundRun).where(
                        InboxBackgroundRun.batch_id == batch_id,
                        InboxBackgroundRun.attempt_no == attempt_no,
                    )
                )
                if run is None:
                    return
                run_id = run.id
                events = storage.batch_members(db, identity_id, batch_id)
                candidates = db.scalars(
                    select(Task)
                    .where(
                        Task.identity_id == identity_id,
                        Task.status.in_(("queued", "running", "waiting_confirmation", "succeeded")),
                    )
                    .order_by(Task.created_at.desc(), Task.id.desc())
                    .limit(20)
                ).all()
                input_payload = storage._input_payload(batch_id, events, candidates)
                input_payload["processor_version"] = batch.processor_version
                goal = storage._json(input_payload)
            async with self._total, self._background:
                workspace = self.cfg.workspace_root / "inbox" / identity_id / batch_id / f"attempt-{attempt_no}"
                workspace.mkdir(parents=True, exist_ok=True)
                request = RunRequest(
                    goal=goal,
                    workspace=workspace,
                    adapter=self.cfg.adapter,
                    environment=self.cfg.environment,
                    timeout_seconds=self.cfg.timeout_seconds,
                    request_id=f"inbox:{batch_id}:{attempt_no}",
                )
                try:
                    request_payload, admission_principal = self._admission_request(
                        identity_id=identity_id,
                        owner_user_id=owner_user_id,
                        run_kind=RunKind.INBOX_ANALYSIS,
                        platform_run_id=run_id,
                        text=goal,
                        request_id=request.request_id or f"inbox:{batch_id}:{attempt_no}",
                    )
                    admission_decision = await asyncio.to_thread(
                        self.admission.admit, request_payload
                    )
                except AdmissionBlocked as exc:
                    self._mark_admission_blocked(
                        identity_id, owner_user_id, batch_id, run_id, exc
                    )
                    return
                handle = await self.runtime.submit(request)
                with db_session.SessionLocal() as db, db.begin():
                    storage.attach_runtime(db, run_id, handle.run_id)
                reports: list[Usage] = []
                try:
                    async for event in handle.events():
                        if event.usage is not None:
                            reports.append(event.usage)
                    result = await handle.wait()
                finally:
                    if handle.state.is_terminal and handle.state.value != "failed":
                        try:
                            handle.release()
                        except Exception:  # noqa: BLE001 - cleanup is reported by Runtime
                            pass
                usage = aggregate_usage(reports, result.usage)
                status = "succeeded" if result.status is FinalStatus.SUCCEEDED else "failed"
                with db_session.SessionLocal() as db, db.begin():
                    storage.save_run_result(
                        db,
                        identity_id=identity_id,
                        run_id=run_id,
                        usage=usage.payload(),
                        status=status,
                        error_code=result.error_category,
                        cleanup_confirmed=bool(result.cleanup_confirmed),
                        finished_at=self.clock(),
                    )
                self._finalize_admission(
                    admission_decision,
                    admission_principal,
                    usage,
                    status=status,
                    error_code=result.error_category,
                    request_id=request.request_id or f"inbox:{batch_id}:{attempt_no}",
                )
                if status != "succeeded" or not result.text:
                    self._fail_batch(identity_id, owner_user_id, batch_id, attempt_no, "runtime_failed")
                    return
                try:
                    summary, proposals = self.parse_result(
                        result.text,
                        batch_id=batch_id,
                        allowed_event_ids=[row.id for row in events],
                        allowed_task_ids=[row.id for row in candidates],
                    )
                except InboxError:
                    self._fail_batch(identity_id, owner_user_id, batch_id, attempt_no, "invalid_result")
                    return
                with db_session.SessionLocal() as db, db.begin():
                    storage.apply_result(
                        db,
                        cfg=self.cfg,
                        identity_id=identity_id,
                        owner_user_id=owner_user_id,
                        batch_id=batch_id,
                        attempt_no=attempt_no,
                        summary=summary,
                        proposals=proposals,
                        now=self.clock(),
                    )
                await asyncio.to_thread(self._maybe_auto_create, identity_id, owner_user_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - only the category is logged
            logger.warning(
                "inbox analysis failed",
                extra={"error_type": type(exc).__name__, "error_category": "internal_error"},
            )
            if run_id and attempt_no:
                self._fail_batch(identity_id, owner_user_id, batch_id, attempt_no, "runtime_failed")

    def _fail_batch(
        self, identity_id: str, owner_user_id: str, batch_id: str, attempt_no: int, code: str
    ) -> None:
        with db_session.SessionLocal() as db, db.begin():
            storage.mark_batch_failure(
                db,
                cfg=self.cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                batch_id=batch_id,
                attempt_no=attempt_no,
                error_code=code,
                now=self.clock(),
            )

    def parse_result(
        self,
        text: str,
        *,
        batch_id: str,
        allowed_event_ids: list[str],
        allowed_task_ids: list[str] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Strict six-branch whitelist. Any violation produces no work object."""
        try:
            data = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise invalid("分析输出不是合法 JSON") from None
        if not isinstance(data, dict) or set(data) != _TOP_KEYS:
            raise invalid("分析输出顶层字段不正确")
        if data["batch_id"] != batch_id:
            raise invalid("分析输出 batch_id 与本批不一致")
        summary = data["summary"]
        if not isinstance(summary, str) or len(summary.encode("utf-8")) > 8 * 1024:
            raise invalid("summary 格式或长度不正确")
        items = data["proposals"]
        if not isinstance(items, list) or len(items) > 10:
            raise invalid("proposals 不是数组或超过 10 项")
        allowed = set(allowed_event_ids)
        visible_tasks = set(allowed_task_ids or ())
        keys: set[str] = set()
        result: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                raise invalid("proposal 必须是对象")
            disposition = item.get("disposition")
            if disposition not in _BRANCH_KEYS:
                raise invalid("disposition 不受支持")
            expected = _COMMON_KEYS | _BRANCH_KEYS[disposition]
            if set(item) != expected:
                raise invalid("proposal 字段不符合分支白名单")
            key = item["proposal_key"]
            if not isinstance(key, str) or not key.strip() or len(key) > 100 or key in keys:
                raise invalid("proposal_key 为空、过长或重复")
            keys.add(key)
            refs = item["source_event_ids"]
            if (
                not isinstance(refs, list)
                or not refs
                or any(not isinstance(ref, str) for ref in refs)
                or len(set(refs)) != len(refs)
                or not set(refs).issubset(allowed)
            ):
                raise invalid("来源事件不属于本批")
            explanation = item["explanation"]
            if not isinstance(explanation, str) or not explanation.strip() or len(explanation.encode("utf-8")) > 4 * 1024:
                raise invalid("explanation 为空或超过上限")
            payload: dict[str, Any] = {}
            if disposition in {"notify", "human_todo"}:
                title = item["title"]
                if not isinstance(title, str) or not title.strip() or len(title) > 200:
                    raise invalid("title 为空或超过上限")
                payload["title"] = title.strip()
            if disposition == "human_todo":
                detail = item["detail"]
                if not isinstance(detail, str) or len(detail.encode("utf-8")) > 8 * 1024:
                    raise invalid("detail 超过上限")
                payload["detail"] = detail
            if disposition == "existing_task":
                task_id = item["existing_task_id"]
                if not isinstance(task_id, str) or task_id not in visible_tasks:
                    raise invalid("existing_task_id 不在本次可见候选中")
                payload["existing_task_id"] = task_id
            if disposition == "task_candidate":
                title = item["title"]
                goal = item["goal"]
                acceptance = item["acceptance_criteria"]
                if not isinstance(title, str) or not title.strip() or len(title) > 200:
                    raise invalid("title 为空或超过上限")
                if not isinstance(goal, str) or not goal.strip() or len(goal.encode("utf-8")) > 32 * 1024:
                    raise invalid("goal 为空或超过上限")
                if not isinstance(acceptance, str) or not acceptance.strip() or len(acceptance.encode("utf-8")) > 32 * 1024:
                    raise invalid("acceptance_criteria 为空或超过上限")
                payload.update({"title": title.strip(), "goal": goal.strip(), "acceptance_criteria": acceptance.strip()})
            result.append(
                {
                    "proposal_key": key.strip(),
                    "disposition": disposition,
                    "source_event_ids": list(refs),
                    "explanation": explanation,
                    "payload": payload,
                }
            )
        return summary, result

    def _maybe_auto_create(self, identity_id: str, owner_user_id: str) -> None:
        """The second default-closed rule. Server config is the only authority."""
        if not self.cfg.auto_create_enabled:
            return
        with db_session.SessionLocal() as db, db.begin():
            source = db.scalar(
                select(InboxSource).where(
                    InboxSource.identity_id == identity_id,
                    InboxSource.owner_user_id == owner_user_id,
                )
            )
            allowed_keys = set(((source.fixture_config or {}).get("auto_proposal_keys") or [])) if source else set()
            rows = db.scalars(
                select(InboxProposal).where(
                    InboxProposal.identity_id == identity_id,
                    InboxProposal.owner_user_id == owner_user_id,
                    InboxProposal.disposition == "task_candidate",
                    InboxProposal.task_id.is_(None),
                    InboxProposal.status == "accepted",
                )
            ).all()
            targets = [row.id for row in rows if row.proposal_key in allowed_keys]
        for proposal_id in targets:
            self.confirm(identity_id, owner_user_id, proposal_id, auto=True)

    # ----- proposals and work items -------------------------------------

    def proposals(
        self, identity_id: str, owner_user_id: str, cursor: str | None, limit: int
    ) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return storage.list_proposals(db, identity_id, owner_user_id, cursor, limit, self.clock())

    def proposal(self, identity_id: str, owner_user_id: str, proposal_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            row = storage.get_proposal(db, identity_id, owner_user_id, proposal_id)
            return storage.proposal_payload(
                db, row, identity_id=identity_id, owner_user_id=owner_user_id, now=self.clock()
            )

    def confirm(
        self, identity_id: str, owner_user_id: str, proposal_id: str, *, auto: bool = False
    ) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            result = storage.confirm_proposal(
                db,
                cfg=self.cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                proposal_id=proposal_id,
                tasks=self.tasks,
                now=self.clock(),
            )
        self.tasks.wake()
        return result

    def cancel(self, identity_id: str, owner_user_id: str, proposal_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            return storage.cancel_proposal(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                proposal_id=proposal_id,
                now=self.clock(),
            )

    def work_items(
        self, identity_id: str, owner_user_id: str, cursor: str | None, limit: int
    ) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return storage.list_work_items(db, identity_id, owner_user_id, cursor, limit)

    def resolve_todo(
        self,
        identity_id: str,
        owner_user_id: str,
        work_item_id: str,
        payload: object,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise invalid("请求体必须是对象")
        status = payload.get("status")
        expected_version = payload.get("expected_version")
        request_id = payload.get("request_id")
        if not isinstance(expected_version, int) or isinstance(expected_version, bool):
            raise invalid("expected_version 必须是整数", ["expected_version"])
        if not isinstance(request_id, str):
            raise invalid("request_id 必须是字符串", ["request_id"])
        with db_session.SessionLocal() as db, db.begin():
            return storage.resolve_todo(
                db,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                work_item_id=work_item_id,
                status=status,
                expected_version=expected_version,
                request_id=request_id,
                now=self.clock(),
            )

    def advancements(
        self,
        identity_id: str,
        owner_user_id: str,
        task_id: str,
        cursor: str | None,
        limit: int,
    ) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return storage.list_advancements(db, identity_id, owner_user_id, task_id, cursor, limit)

    # ----- tracking and default-closed advancement ----------------------

    async def sync_all_tracking(self) -> list[dict[str, Any]]:
        with db_session.SessionLocal() as db:
            sources = db.scalars(
                select(InboxSource).where(InboxSource.enabled.is_(True))
            ).all()
        waiting: list[dict[str, Any]] = []
        for source in sources:
            waiting.extend(
                await asyncio.to_thread(self.sync_tracking, source.identity_id, source.owner_user_id)
            )
        return waiting

    def sync_tracking(self, identity_id: str, owner_user_id: str) -> list[dict[str, Any]]:
        with db_session.SessionLocal() as db, db.begin():
            waiting = storage.sync_tracking(
                db,
                cfg=self.cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                now=self.clock(),
            )
        if self.cfg.advancement_enabled:
            for item in waiting:
                self._prepare_advancement(identity_id, owner_user_id, item)
        return waiting

    def _prepare_advancement(
        self, identity_id: str, owner_user_id: str, item: dict[str, Any]
    ) -> None:
        if item.get("question_type") != "clarification":
            return
        with db_session.SessionLocal() as db, db.begin():
            source = db.scalar(
                select(InboxSource).where(
                    InboxSource.identity_id == identity_id,
                    InboxSource.owner_user_id == owner_user_id,
                )
            )
            clarifications = ((source.fixture_config or {}).get("clarifications") or {}) if source else {}
            task = db.scalar(
                select(Task).where(Task.id == item["task_id"], Task.identity_id == identity_id)
            )
            if task is None or task.status != "waiting_confirmation":
                return
            snapshot = dict(task.confirmation_snapshot or {})
            fixture_id = str(snapshot.get("question_fixture_id") or "")
            fixture = clarifications.get(fixture_id)
            if not isinstance(fixture, dict) or not snapshot.get("confirmed"):
                return  # no registered fixture or no confirmed material: stay human
            reserved = storage.reserve_advancement(
                db,
                cfg=self.cfg,
                identity_id=identity_id,
                owner_user_id=owner_user_id,
                task=task,
                fixture=fixture,
                now=self.clock(),
            )
            if reserved is None:
                return
            _, context = reserved
            advancement_id = context["advancement_id"]
            with db.begin_nested():
                storage.create_run(
                    db,
                    cfg=self.cfg,
                    identity_id=identity_id,
                    owner_user_id=owner_user_id,
                    purpose="inbox_advancement",
                    batch_id=None,
                    action_id=context["action_id"],
                    attempt_no=1,
                    now=self.clock(),
                )
        self._spawn(
            self._run_advancement(identity_id, owner_user_id, advancement_id, context),
            f"inbox-adv-{advancement_id[:8]}",
        )

    async def _run_advancement(
        self,
        identity_id: str,
        owner_user_id: str,
        advancement_id: str,
        context: dict[str, Any],
    ) -> None:
        run_id: str | None = None
        admission_decision: AdmissionDecision | None = None
        admission_principal: Any = None
        try:
            self._assert_runtime_supported()
            with db_session.SessionLocal() as db:
                run = db.scalar(
                    select(InboxBackgroundRun).where(
                        InboxBackgroundRun.action_id == context["action_id"],
                        InboxBackgroundRun.purpose == "inbox_advancement",
                    )
                )
                if run is None:
                    return
                run_id = run.id
            goal = storage._json(
                {
                    "purpose": "inbox_advancement",
                    "policy_id": POLICY_ID,
                    "policy_version": POLICY_VERSION,
                    "request_id": context["request_id"],
                    "question": context["question"],
                    "allowed_materials": context["materials"],
                    "allowed_evidence_refs": context["evidence_refs"],
                    "instruction": "只返回 action/request_id/evidence_refs/answer/reason",
                }
            )
            async with self._total, self._background:
                workspace = self.cfg.workspace_root / "inbox" / identity_id / "advancements" / advancement_id
                workspace.mkdir(parents=True, exist_ok=True)
                request = RunRequest(
                    goal=goal,
                    workspace=workspace,
                    adapter=self.cfg.adapter,
                    environment=self.cfg.environment,
                    timeout_seconds=self.cfg.timeout_seconds,
                    request_id=f"inbox-adv:{advancement_id}",
                )
                try:
                    request_payload, admission_principal = self._admission_request(
                        identity_id=identity_id,
                        owner_user_id=owner_user_id,
                        run_kind=RunKind.INBOX_ADVANCEMENT,
                        platform_run_id=run_id,
                        text=goal,
                        request_id=request.request_id or f"inbox-adv:{advancement_id}",
                    )
                    admission_decision = await asyncio.to_thread(
                        self.admission.admit, request_payload
                    )
                except AdmissionBlocked as exc:
                    self._mark_advancement_blocked(
                        identity_id, owner_user_id, run_id, exc
                    )
                    return
                handle = await self.runtime.submit(request)
                with db_session.SessionLocal() as db, db.begin():
                    storage.attach_runtime(db, run_id, handle.run_id)
                reports: list[Usage] = []
                try:
                    async for event in handle.events():
                        if event.usage is not None:
                            reports.append(event.usage)
                    result = await handle.wait()
                finally:
                    if handle.state.is_terminal and handle.state.value != "failed":
                        try:
                            handle.release()
                        except Exception:  # noqa: BLE001
                            pass
                usage = aggregate_usage(reports, result.usage)
                with db_session.SessionLocal() as db, db.begin():
                    storage.save_run_result(
                        db,
                        identity_id=identity_id,
                        run_id=run_id,
                        usage=usage.payload(),
                        status="succeeded" if result.status is FinalStatus.SUCCEEDED else "failed",
                        error_code=result.error_category,
                        cleanup_confirmed=bool(result.cleanup_confirmed),
                        finished_at=self.clock(),
                    )
                self._finalize_admission(
                    admission_decision,
                    admission_principal,
                    usage,
                    status="succeeded" if result.status is FinalStatus.SUCCEEDED else "failed",
                    error_code=result.error_category,
                    request_id=request.request_id or f"inbox-adv:{advancement_id}",
                )
            action, reason, answer, refs = self._evaluate_advancement(
                result.text if result.status is FinalStatus.SUCCEEDED else None,
                result.error_category or "runtime_failed",
                context,
            )
            with db_session.SessionLocal() as db, db.begin():
                storage.complete_advancement(
                    db,
                    cfg=self.cfg,
                    identity_id=identity_id,
                    owner_user_id=owner_user_id,
                    advancement_id=advancement_id,
                    action=action,
                    reason=reason,
                    answer=answer,
                    evidence_refs=refs,
                    now=self.clock(),
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - an attempt still consumed its budget
            logger.warning("inbox advancement failed", extra={"error_category": "internal_error"})
            with db_session.SessionLocal() as db, db.begin():
                storage.complete_advancement(
                    db,
                    cfg=self.cfg,
                    identity_id=identity_id,
                    owner_user_id=owner_user_id,
                    advancement_id=advancement_id,
                    action="escalate",
                    reason="runtime_failed",
                    answer=None,
                    evidence_refs=[],
                    now=self.clock(),
                )

    def _evaluate_advancement(
        self, text: str | None, error_code: str, context: dict[str, Any]
    ) -> tuple[str, str, str | None, list[str]]:
        if not text:
            return "escalate", error_code, None, []
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return "escalate", "invalid_result", None, []
        if not isinstance(data, dict) or set(data) != {"action", "request_id", "evidence_refs", "answer", "reason"}:
            return "escalate", "invalid_result", None, []
        if data.get("request_id") != context["request_id"]:
            return "escalate", "request_mismatch", None, []
        refs = data.get("evidence_refs")
        allowed_refs = set(context["evidence_refs"])
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            return "escalate", "invalid_evidence", None, []
        if not set(refs).issubset(allowed_refs):
            return "escalate", "evidence_out_of_scope", None, []
        if data.get("action") == "escalate":
            reason = data.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                return "escalate", "invalid_result", None, []
            return "escalate", reason, None, list(refs)
        if data.get("action") != "answer":
            return "escalate", "invalid_action", None, []
        answer = data.get("answer")
        if not isinstance(answer, str) or not answer.strip() or len(answer.encode("utf-8")) > 4 * 1024:
            return "escalate", "invalid_answer", None, []
        # Deterministic comparison against the registered fixture, not trust in
        # the model's confidence or a free-form generated answer.
        if _normalize_answer(answer) != _normalize_answer(context["answer_value"]):
            return "escalate", "answer_not_confirmed_by_fixture", None, list(refs)
        if not refs:
            return "escalate", "evidence_required", None, []
        return "answer", "registered_mock_fixture_match", answer, list(refs)
