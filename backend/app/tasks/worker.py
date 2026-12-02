"""The Worker: one of a fixed number of slots, each running one task at a time.

A Worker claims a task, prepares its workspace, hands it to the Runtime and is
the only reader of the run's events. It never decides why a run ended; it
records what the Runtime and the registered stop reason say. The slot is
released only after the final state is saved.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..auth.context import current_identity
from ..chat.storage import safe_category, safe_message
from ..chat.usage import aggregate_usage
from ..connectors.injection import (
    ConnectorInjection,
    allowed_connector_ids,
    build_injection,
)
from ..core.config import settings
from ..db import session as db_session
from ..db.models import utc_now
from ..mcp.cli import RunCliConfig
from ..models.runtime_env import resolve_runtime_selection
from ..runtime.contracts import EventType, RunEvent, RunRequest, RunResult, Usage
from ..runtime.errors import CapabilityUnsupported, PluginUnavailable, RuntimeValidationError
from ..runtime.manager import RunHandle, RuntimeManager
from .config import RESULT_DIR, TaskConfig
from .files import artifact_type, collect_files, result_dir_of, sha256_of, store
from .storage import (
    MESSAGES,
    ArtifactDraft,
    EventDraft,
    RunFinish,
    attach_runtime_run,
    claim_task,
    finish_run,
    save_connector_scope,
    save_events,
)
from .templates import TemplateError, copy_template, template_dir

logger = logging.getLogger("superagent.tasks")


class SaveFailed(Exception):
    """A database write failed after its bounded retries. The run must be stopped."""


class Gate:
    """What the scheduler and the Workers share: the wake-up and the pause."""

    def __init__(self) -> None:
        self.epoch = 0
        self.paused = False
        self.closing = False
        self._event = asyncio.Event()

    def wake(self) -> None:
        """A task was created or a slot is free. Losing a wake-up is harmless."""
        self.epoch += 1
        self._event.set()

    async def _wait_for_wake(self, seen: int) -> None:
        while self.epoch <= seen:
            await self._event.wait()
            self._event.clear()

    async def wait(self, seen: int, timeout: float) -> int:
        """Return when a newer wake-up than `seen` arrived, or after the scan interval."""
        try:
            await asyncio.wait_for(self._wait_for_wake(seen), timeout)
        except TimeoutError:
            pass
        return self.epoch


@dataclass
class Unconfirmed:
    """Identifiers of a run whose final state could not be saved. Nothing else is kept."""

    task_id: str
    run_id: str
    cleanup_confirmed: bool
    resource_ref: str | None


@dataclass
class _Active:
    """A claimed task while this process owns it. Touched on the event loop only."""

    task_id: str
    run_id: str
    template_id: str | None
    workspace: Path
    handle: RunHandle | None = None
    # The external connectors granted to this run: ids, versions and tools.
    connector_scope: tuple[dict[str, Any], ...] = ()
    # The run's `.mcp.json`; it is removed when the run reaches its end.
    mcp_config: RunCliConfig | None = None
    # A stop that arrived before the handle existed; honoured the moment it does.
    cancel_pending: bool = False
    stop_sent: bool = False
    pending: list[EventDraft] = field(default_factory=list)
    activity_at: datetime | None = None
    started_at: datetime | None = None
    flushed_at: float = 0.0
    saved_bytes: int = 0
    truncated: bool = False
    # A periodic flush failed; the run is being stopped and will be reported.
    save_failed: bool = False
    reports: list[Usage] = field(default_factory=list)
    result_text: str | None = None
    notes: list[tuple[str, str]] = field(default_factory=list)


def _naive(value: datetime) -> datetime:
    """Naive UTC, matching what MySQL stores."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def clip(text: str | None, limit: int) -> tuple[str, bool]:
    """Cut on a UTF-8 character boundary. Returns the text and whether it was cut."""
    if not text:
        return "", False
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False
    return raw[:limit].decode("utf-8", "ignore"), True


def _submit_category(exc: BaseException) -> str:
    if isinstance(exc, RuntimeValidationError):
        return "invalid_config"
    if isinstance(exc, CapabilityUnsupported):
        return "capability_unsupported"
    if isinstance(exc, PluginUnavailable):
        return "plugin_unavailable"
    return "start_failed"


class Worker:
    """Claims tasks one at a time. Each claim owns exactly one Runtime run."""

    def __init__(
        self,
        index: int,
        cfg: TaskConfig,
        runtime: RuntimeManager,
        active: dict[str, _Active],
        gate: Gate,
        clock: Callable[[], datetime],
        *,
        scan_seconds: float,
        on_unconfirmed: Callable[[Unconfirmed], None] = lambda entry: None,
    ) -> None:
        self.id = f"task-worker-{index}"
        self.cfg = cfg
        self.runtime = runtime
        self._active = active
        self.gate = gate
        self.clock = clock
        self._scan_seconds = scan_seconds
        self._on_unconfirmed = on_unconfirmed
        self._side: set[asyncio.Task[None]] = set()

    # ----- main loop ------------------------------------------------------

    async def run(self) -> None:
        seen = self.gate.epoch
        while True:
            worked = False
            try:
                worked = await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the Worker alive
                logger.error(
                    "task worker failed",
                    extra={
                        "event_type": "task_worker_error",
                        "error_type": type(exc).__name__,
                        "error_category": "internal_error",
                    },
                )
            if worked:
                continue
            seen = await self.gate.wait(seen, self._scan_seconds)

    async def _tick(self) -> bool:
        if self.gate.paused or self.gate.closing:
            return False
        claimed = await asyncio.to_thread(self._claim)
        if claimed is None:
            return False
        task_id, run_id, template_id = claimed
        active = _Active(
            task_id=task_id,
            run_id=run_id,
            template_id=template_id,
            workspace=self.cfg.workspace_base / task_id,
        )
        # Registered before anything else can run: a stop arriving now finds it.
        self._active[task_id] = active
        try:
            await self._execute(active)
        except asyncio.CancelledError:
            raise
        except SaveFailed:
            # The database is failing: stop the run, then report what is confirmed.
            await self._abandon(active, "save_failed")
        except Exception as exc:  # noqa: BLE001 - the row must not stay "running" for nothing
            await self._abandon(active, "worker_error", exc)
        finally:
            self._active.pop(task_id, None)
        return True

    # ----- short transactions on a worker thread ------------------------

    def _claim(self) -> tuple[str, str, str | None] | None:
        with db_session.SessionLocal() as db, db.begin():
            return claim_task(
                db,
                self.id,
                self.clock(),
                self._snapshot(),
                "tasks/{task_id}",
                self.cfg.adapter,
                self.cfg.model_id,
                self.cfg.environment,
            )

    def _snapshot(self) -> dict[str, Any]:
        """The execution configuration of this deployment, kept with every run."""
        return {
            "cli": self.cfg.adapter,
            "model": self.cfg.model_id,
            "environment": self.cfg.environment,
            "timeout_seconds": self.cfg.timeout_seconds,
            "permission_mode": self.cfg.permission_mode,
            "allowed_tools": list(self.cfg.allowed_tools),
            "allowed_env_keys": list(self.cfg.allowed_env_keys),
        }

    def _save_connector_scope(self, run_id: str, scope: list[dict[str, Any]]) -> None:
        with db_session.SessionLocal() as db, db.begin():
            save_connector_scope(db, run_id, scope)

    def _prepare_connectors(
        self, active: _Active, identity_id: str | None
    ) -> ConnectorInjection | None:
        """Resolve the external connectors this run may use.

        The server's allow-list decides which connectors are considered; each
        one is then checked again for its enabled state, its credential and its
        tool list. A connector that fails one check is not injected.
        """
        allowed = allowed_connector_ids(settings, "task")
        if not allowed or not identity_id:
            return None
        injection = build_injection(
            active.workspace,
            identity_id,
            identity_id,
            allowed,
            public_url=settings.mcp_public_url,
            settings=settings,
        )
        if not injection.scope:
            # Nothing was granted: the run keeps the server-side configuration.
            injection.config.cleanup()
            return None
        return injection

    def _stop_reason(self, task_id: str) -> str | None:
        with db_session.SessionLocal() as db:
            from ..db.models import Task

            task = db.get(Task, task_id)
            return task.stop_reason if task is not None else None

    def _prepare(self, active: _Active) -> list[tuple[str, str]]:
        """Create the task's own workspace and copy the chosen template into it."""
        active.workspace.mkdir(parents=True, exist_ok=True)
        directory = template_dir(self.cfg.template_root, active.template_id)
        if active.template_id and directory is None:
            raise TemplateError("template_invalid", "输入模板不存在或不可用")
        if directory is None:
            return []  # no template: an empty directory
        notes = copy_template(directory, active.workspace, self.cfg.max_template_bytes)
        return [("template_note", note) for note in notes]

    def _save_events(
        self,
        active: _Active,
        drafts: list[EventDraft],
        activity_at: datetime | None,
        started_at: datetime | None,
        truncated: bool,
    ) -> None:
        with db_session.SessionLocal() as db, db.begin():
            save_events(
                db,
                active.run_id,
                drafts,
                self.clock(),
                activity_at=activity_at,
                started_at=started_at,
                truncated=truncated,
            )

    @staticmethod
    def _goal_prompt(goal: str, criteria: list[str]) -> str:
        lines = [goal, ""]
        if criteria:
            lines.append("验收要求：")
            lines.extend(f"{index}. {item}" for index, item in enumerate(criteria, 1))
        else:
            lines.append("验收要求：尚未提供，请在结果中说明需要补充的验收点。")
        lines.append("")
        lines.append(
            f"交付要求：把交付文件放在工作区的 {RESULT_DIR}/ 目录下，"
            "并在最终说明中列出改动与未完成事项。"
        )
        return "\n".join(lines)

    def _task_goal(self, task_id: str) -> str:
        from ..db.models import Task

        with db_session.SessionLocal() as db:
            task = db.get(Task, task_id)
            return self._goal_prompt(task.goal, list(task.acceptance_criteria or []))

    def _task_identity(self, task_id: str) -> str | None:
        from ..db.models import Task

        with db_session.SessionLocal() as db:
            task = db.get(Task, task_id)
            return task.identity_id if task is not None else None

    # ----- one claimed task ----------------------------------------------

    async def _execute(self, active: _Active) -> None:
        # A cancel may have arrived between the claim and now: nothing is started.
        reason = await asyncio.to_thread(self._stop_reason, active.task_id)
        if reason is not None:
            await self._end_before_start(active, reason)
            return
        try:
            notes = await asyncio.to_thread(self._prepare, active)
        except TemplateError as exc:
            logger.warning(
                "task template could not be used",
                extra={
                    "task_id": active.task_id,
                    "error_category": exc.code,
                    "detail": exc.note,
                },
            )
            await self._final(
                active,
                self._finish(
                    active, "failed", exc.code, warnings=[("template_note", exc.note)]
                ),
            )
            return
        except OSError as exc:
            logger.warning(
                "task workspace could not be prepared",
                extra={
                    "task_id": active.task_id,
                    "error_type": type(exc).__name__,
                    "error_category": "start_failed",
                },
            )
            await self._final(active, self._finish(active, "failed", "start_failed"))
            return
        active.notes.extend(notes)
        # Checked again right before the launch: a cancel registered in between stops it.
        reason = await asyncio.to_thread(self._stop_reason, active.task_id)
        if reason is not None:
            await self._end_before_start(active, reason)
            return
        goal = await asyncio.to_thread(self._task_goal, active.task_id)
        # The worker has no request context. Bind the tenant recorded on the
        # claimed task before resolving its model source, then reset it; a task
        # with no stored identity keeps the original server-side configuration.
        identity_id = await asyncio.to_thread(self._task_identity, active.task_id)
        context_token = current_identity.set(identity_id) if identity_id else None
        try:
            selection = (
                await asyncio.to_thread(
                    resolve_runtime_selection,
                    identity_id,
                    workspace=active.workspace,
                )
                if identity_id
                else None
            )
            bound = selection is not None and selection.cli_key != "local"
            request = RunRequest(
                goal=goal,
                workspace=active.workspace,
                adapter=selection.adapter if bound else self.cfg.adapter,
                environment=self.cfg.environment,
                timeout_seconds=self.cfg.timeout_seconds,
                model_id=(selection.model_id if bound else None) or self.cfg.model_id,
                request_id=active.task_id,
                extra_env=selection.extra_env if bound else {},
                allowed_model_ids=(
                    list(selection.allowed_model_ids) if bound and selection.allowed_model_ids else None
                ),
                cli_key=selection.cli_key if bound else "local",
                config_home=selection.config_home if bound else None,
                provider_env_ref=selection.provider_env_ref if bound else None,
            )
        finally:
            if context_token is not None:
                current_identity.reset(context_token)
        # The external connectors of lesson 13 are resolved now, not at claim
        # time: a connection that was disabled or revoked in the meantime must
        # not enter this run.
        injection = await asyncio.to_thread(
            self._prepare_connectors, active, identity_id
        )
        if injection is not None:
            active.mcp_config = injection.config
            active.connector_scope = injection.scope
            request = replace(request, extra_env={**request.extra_env, **injection.env})
            # The granted scope belongs to this run only.
            await self._write(
                "connector_scope",
                lambda: self._save_connector_scope(active.run_id, list(injection.scope)),
            )
        handle = await self._submit(active, request)
        if handle is None:
            return
        # Events can stop arriving for a long time while the process is still
        # running. The tail is flushed on a timer, not only when an event arrives.
        flusher = asyncio.create_task(
            self._periodic_flush(active), name=f"task-flush-{active.task_id[:12]}"
        )
        try:
            async for event in handle.events():
                self._on_event(active, event)
                await self._flush(active)
            result = await handle.wait()
            await self._flush(active, force=True)
            if active.save_failed:
                raise SaveFailed
        except asyncio.CancelledError:
            raise
        except SaveFailed:
            raise
        except Exception as exc:  # noqa: BLE001 - the handle is unusable: confirm the exit, if any
            await self._abandon(active, "handle_lost", exc)
            return
        finally:
            flusher.cancel()
            await asyncio.gather(flusher, return_exceptions=True)
        await self._settle(active, result)

    async def _end_before_start(self, active: _Active, reason: str) -> None:
        """Ended without ever starting the CLI: nothing needs cleaning up."""
        runtime_status = "cancelled" if reason == "user_cancelled" else "timed_out"
        await self._final(active, self._finish(active, runtime_status))

    async def _submit(self, active: _Active, request: RunRequest) -> RunHandle | None:
        submitting = asyncio.ensure_future(self.runtime.submit(request))
        done, _ = await asyncio.wait({submitting}, timeout=self.cfg.startup_deadline_seconds)
        if not done:
            # No handle within the controlled start-up period. The late handle, if
            # any, is stopped the moment it arrives.
            submitting.add_done_callback(lambda future: self._late_handle(future))
            logger.error(
                "task run handle not available in time",
                extra={
                    "task_id": active.task_id,
                    "event_type": "task_handle_unavailable",
                    "error_category": "handle_unavailable",
                },
            )
            await self._final(
                active, self._finish(active, "failed", "handle_unavailable", confirmed=False)
            )
            return None
        try:
            handle = submitting.result()
        except Exception as exc:  # noqa: BLE001 - nothing started: report, never switch CLI
            code = _submit_category(exc)
            logger.warning(
                "task run could not start",
                extra={
                    "task_id": active.task_id,
                    "error_type": type(exc).__name__,
                    "error_category": code,
                },
            )
            await self._final(active, self._finish(active, "failed", code))
            return None
        # No `await` between the handle arriving and it being published: a stop asked
        # before it sets `cancel_pending`; one asked after it cancels the handle.
        active.handle = handle
        if active.cancel_pending:
            await self._stop(active)
        # The Runtime ID is saved only now that the handle exists.
        await asyncio.to_thread(self._attach, active, handle)
        return handle

    def _attach(self, active: _Active, handle: RunHandle) -> None:
        try:
            with db_session.SessionLocal() as db, db.begin():
                attach_runtime_run(
                    db, active.run_id, handle.run_id, handle.resource_id, self.clock()
                )
        except Exception as exc:  # noqa: BLE001 - the final write repeats it
            logger.warning(
                "task runtime id could not be saved",
                extra={"task_id": active.task_id, "error_type": type(exc).__name__},
            )

    def _late_handle(self, future: asyncio.Future[RunHandle]) -> None:
        if future.cancelled() or future.exception() is not None:
            return
        handle = future.result()
        task = asyncio.create_task(self._stop_late(handle), name=f"task-late-{handle.run_id[:8]}")
        self._side.add(task)
        task.add_done_callback(self._side.discard)

    @staticmethod
    async def _stop_late(handle: RunHandle) -> None:
        """A handle that arrived after its task was reported interrupted must not keep running."""
        try:
            await handle.cancel()
            result = await handle.wait()
            if not result.cleanup_confirmed:
                await handle.retry_cleanup()
            handle.release()
        except Exception as exc:  # noqa: BLE001 - logged; the Runtime closes what is left
            logger.error(
                "late task handle could not be stopped",
                extra={
                    "run_id": handle.run_id,
                    "error_type": type(exc).__name__,
                    "error_category": "cleanup_unconfirmed",
                },
            )

    async def _stop(self, active: _Active) -> None:
        """Forward a registered stop to the run of this task, once."""
        if active.handle is None:
            active.cancel_pending = True
            return
        if active.stop_sent:
            return
        active.stop_sent = True
        await active.handle.cancel()

    # ----- events ---------------------------------------------------------

    def _on_event(self, active: _Active, event: RunEvent) -> None:
        """Keep what is worth saving. Every Runtime event counts as activity."""
        # One clock for the Worker and the Watchdog, so tests can control both.
        at = self.clock()
        active.activity_at = at
        if event.type == EventType.STARTED:
            active.started_at = at
            active.pending.append(EventDraft("started", "CLI 已启动"))
        elif event.type == EventType.OUTPUT:
            self._save_output(active, event.text or "")
        elif event.type == EventType.USAGE:
            if event.usage is not None:
                active.reports.append(event.usage)
        elif event.type == EventType.ERROR:
            category = safe_category(event.error_category)
            if category == "display_truncated":
                active.pending.append(
                    EventDraft(
                        "warning",
                        "输出超过运行时缓冲上限，后续输出未展示",
                        "display_truncated",
                    )
                )
                active.truncated = True
            else:
                active.pending.append(
                    EventDraft("error", safe_message(category), category)
                )
        elif event.type == EventType.FINISHED:
            # The complete final text replaces whatever was there, it is never appended.
            active.result_text = event.result_text

    def _save_output(self, active: _Active, text: str) -> None:
        if not text:
            return
        remaining = self.cfg.max_events_bytes - active.saved_bytes
        if remaining <= 0:
            return  # already cut once; the run keeps being read for its end and usage
        content, cut = clip(text, remaining)
        active.pending.append(EventDraft("output", content, truncated=cut))
        active.saved_bytes += len(content.encode("utf-8"))
        if cut or active.saved_bytes >= self.cfg.max_events_bytes:
            active.pending.append(
                EventDraft("warning", MESSAGES["output_save_limit"], "output_save_limit")
            )
            active.truncated = True

    async def _periodic_flush(self, active: _Active) -> None:
        """Flush the tail about once a second even when no more events arrive."""
        while True:
            await asyncio.sleep(1.0)
            try:
                await self._flush(active, force=True)
            except SaveFailed:
                active.save_failed = True
                if active.handle is not None:
                    try:
                        await active.handle.cancel()
                    except Exception:  # noqa: BLE001 - the run is already unusable
                        pass
                return

    async def _flush(self, active: _Active, *, force: bool = False) -> None:
        """Save pending events at most once a second; the last write is forced."""
        if not active.pending and active.activity_at is None:
            return
        if not force and time.monotonic() - active.flushed_at < 1.0:
            return
        drafts = list(active.pending)
        activity_at = active.activity_at
        ok = await self._write(
            "events",
            lambda: self._save_events(
                active, drafts, activity_at, active.started_at, active.truncated
            ),
        )
        if not ok:
            raise SaveFailed
        active.pending.clear()
        active.activity_at = None
        active.flushed_at = time.monotonic()

    # ----- ending ---------------------------------------------------------

    async def _settle(self, active: _Active, result: RunResult) -> None:
        """Write the final state once the Runtime has confirmed how the run ended."""
        handle = active.handle
        assert handle is not None
        confirmed = result.cleanup_confirmed
        if not confirmed and await handle.retry_cleanup():
            result = await handle.wait()
            confirmed = result.cleanup_confirmed
        drafts: list[ArtifactDraft] = []
        if confirmed:
            try:
                drafts = await asyncio.to_thread(self._collect, active)
            except OSError as exc:
                logger.error(
                    "task artifacts could not be collected",
                    extra={
                        "task_id": active.task_id,
                        "error_type": type(exc).__name__,
                        "error_category": "internal_error",
                    },
                )
                active.notes.append(("artifact_note", "结果目录无法读取，未登记文件"))
        text, cut = clip(
            (active.result_text or "") if result.status == "succeeded" else None,
            self.cfg.max_result_bytes,
        )
        finish = RunFinish(
            task_id=active.task_id,
            run_id=active.run_id,
            runtime_status=result.status.value,
            error_category=(
                "cleanup_unconfirmed"
                if not confirmed
                else safe_category(result.error_category)
                if result.error_category
                else None
            ),
            result=text or None,
            truncated=cut or active.truncated,
            started_at=active.started_at,
            finished_at=self.clock(),
            cleanup_confirmed=confirmed,
            resource_ref=result.resource_id,
            runtime_run_id=result.run_id,
            cli_session_ref=result.session_ref,
            usage=aggregate_usage(active.reports, result.usage),
            artifacts=tuple(drafts),
            warnings=tuple(active.notes),
        )
        await self._final(active, finish)

    def _finish(
        self,
        active: _Active,
        runtime_status: str,
        error_category: str | None = None,
        *,
        confirmed: bool = True,
        warnings: list[tuple[str, str]] | None = None,
    ) -> RunFinish:
        """A final state for a run that ended without the Runtime reporting it."""
        return RunFinish(
            task_id=active.task_id,
            run_id=active.run_id,
            runtime_status=runtime_status,
            error_category=error_category,
            result=None,
            truncated=active.truncated,
            started_at=active.started_at,
            finished_at=self.clock(),
            cleanup_confirmed=confirmed,
            resource_ref=active.handle.resource_id if active.handle else None,
            runtime_run_id=active.handle.run_id if active.handle else None,
            cli_session_ref=None,
            usage=None,
            warnings=tuple(active.notes) + tuple(warnings or []),
        )

    async def _final(self, active: _Active, finish: RunFinish) -> None:
        if self.gate.closing:
            # The service is shutting down: the rows are left as they are and the
            # next start reports the run as interrupted.
            self._release(active)
            self._cleanup_config(active)
            return
        ok = await self._write("final", lambda: self._finish_row(active, finish))
        if not ok:
            logger.error(
                "task final state could not be saved",
                extra={
                    "task_id": active.task_id,
                    "run_id": active.run_id,
                    "event_type": "task_final_state_unconfirmed",
                    "error_category": "final_state_unconfirmed",
                },
            )
            self._on_unconfirmed(
                Unconfirmed(
                    task_id=active.task_id,
                    run_id=active.run_id,
                    cleanup_confirmed=finish.cleanup_confirmed,
                    resource_ref=finish.resource_ref,
                )
            )
        self._release(active)
        self._cleanup_config(active)

    def _cleanup_config(self, active: _Active) -> None:
        """Remove the run's MCP configuration file.

        The file lives inside the run workspace. A failure to remove it must
        not change the run result, so it is reported and not raised.
        """
        config = active.mcp_config
        if config is None:
            return
        active.mcp_config = None
        try:
            config.cleanup()
        except Exception as exc:  # noqa: BLE001 - clean-up never changes the result
            logger.warning(
                "task mcp config clean-up failed",
                extra={
                    "task_id": active.task_id,
                    "run_id": active.run_id,
                    "event_type": "task_mcp_config_cleanup_failed",
                    "error_type": type(exc).__name__,
                },
            )

    def _finish_row(self, active: _Active, finish: RunFinish) -> str | None:
        with db_session.SessionLocal() as db, db.begin():
            return finish_run(db, finish, self.clock())

    def _release(self, active: _Active) -> None:
        handle = active.handle
        if handle is None or handle.is_released:
            return
        try:
            handle.release()
        except Exception:  # noqa: BLE001 - cleanup was not confirmed; the Runtime closes it
            logger.error(
                "task run could not be released",
                extra={
                    "task_id": active.task_id,
                    "run_id": active.run_id,
                    "error_category": "cleanup_unconfirmed",
                },
            )

    async def _abandon(self, active: _Active, code: str, exc: BaseException | None = None) -> None:
        """The Worker cannot carry this run on: stop it and report what is confirmed."""
        logger.error(
            "task run abandoned",
            extra={
                "task_id": active.task_id,
                "run_id": active.run_id,
                "event_type": "task_run_abandoned",
                "error_type": type(exc).__name__ if exc else code,
                "error_category": code,
            },
        )
        confirmed, status, category = True, "failed", code
        if active.handle is not None:
            try:
                await active.handle.cancel()
                result = await asyncio.wait_for(
                    active.handle.wait(), timeout=self.cfg.stop_grace_seconds + self.cfg.stop_grace_seconds
                )
                confirmed = result.cleanup_confirmed or await active.handle.retry_cleanup()
                if not confirmed:
                    status, category = "interrupted", "cleanup_unconfirmed"
            except Exception:  # noqa: BLE001 - nothing about the exit is known
                confirmed, status, category = False, "interrupted", "handle_lost"
        await self._final(active, self._finish(active, status, category, confirmed=confirmed))

    async def _write(self, kind: str, action: Callable[[], Any]) -> bool:
        """Retry one database write a bounded number of times. Whatever produced its data is never redone."""
        for attempt in range(1, self.cfg.save_attempts + 1):
            try:
                await asyncio.to_thread(action)
                return True
            except Exception as exc:  # noqa: BLE001 - bounded; the CLI is never re-run
                logger.error(
                    "task write failed",
                    extra={
                        "task_id_write": kind,
                        "error_type": type(exc).__name__,
                        "error_category": "save_failed",
                        "attempt": attempt,
                    },
                )
                if attempt < self.cfg.save_attempts:
                    await asyncio.sleep(self.cfg.save_retry_seconds * attempt)
        return False

    def _collect(self, active: _Active) -> list[ArtifactDraft]:
        """Real files under the result directory, copied into controlled storage."""
        found, skipped = collect_files(
            result_dir_of(active.workspace), self.cfg.max_files, self.cfg.max_file_bytes
        )
        drafts: list[ArtifactDraft] = []
        for index, item in enumerate(found, 1):
            target = store(self.cfg.artifact_root, active.task_id, active.run_id, item, index)
            drafts.append(
                ArtifactDraft(
                    name=item.source.name,
                    type=artifact_type(item.source.name),
                    size_bytes=item.size,
                    sha256=sha256_of(target),
                    storage_path=target.relative_to(self.cfg.artifact_root).as_posix(),
                )
            )
        for note in skipped:
            active.notes.append(("artifact_note", f"{note}，未登记"))
        return drafts


__all__ = ["Gate", "SaveFailed", "Unconfirmed", "Worker"]
