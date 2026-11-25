from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.config import PROJECT_ROOT
from .adapters.base import AgentAdapter
from .config import RuntimeConfig
from .contracts import (
    EnvironmentCapabilities,
    EventType,
    FinalStatus,
    LaunchSpec,
    ParsedEvent,
    ProcessHandle,
    RunEvent,
    RunRequest,
    RunResult,
    RunState,
    Usage,
    utc_now,
)
from .environments.base import EnvironmentPlugin
from .errors import (
    CapabilityUnsupported,
    ConsumerConflict,
    PluginUnavailable,
    RuntimeValidationError,
)

logger = logging.getLogger("superagent.runtime")

AdapterFactory = Callable[[RuntimeConfig], AgentAdapter]
EnvironmentFactory = Callable[[RuntimeConfig], EnvironmentPlugin]

MAX_INPUT_BYTES = 1024 * 1024


class RunHandle:
    def __init__(self, manager: RuntimeManager, run_id: str, request: RunRequest) -> None:
        self.manager = manager
        self.run_id = run_id
        self.request = request
        self._state = RunState.CREATED
        self._events: deque[RunEvent] = deque()
        self._display_bytes = 0
        self._sequence = 0
        self._last_delivered_sequence = 0
        self._new_event = asyncio.Event()
        self._done = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._consumer_count = 0
        self._result: RunResult | None = None
        self._finalized = False
        self._finalized_at: float | None = None
        self._released = False
        self._reclaimable = True
        self._end_reason: FinalStatus | None = None
        self._end_category: str | None = None
        self._cancel_requested = False
        self._truncation_notified = False
        self._result_text: str | None = None
        self._session_ref: str | None = None
        self._usage: Usage | None = None
        self._started_at: datetime | None = None
        self._resource_id: str | None = None
        self._adapter: AgentAdapter | None = None
        self._launch_spec: LaunchSpec | None = None
        self._cleanup_plugin: EnvironmentPlugin | None = None
        self._cleanup_process: ProcessHandle | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def state(self) -> RunState:
        return self._state

    @property
    def is_released(self) -> bool:
        return self._released

    async def events(self) -> AsyncIterator[RunEvent]:
        await self.manager._claim_consumer(self)
        last_sequence = 0
        try:
            while True:
                event = self._next_event(last_sequence)
                if event is None:
                    if self._done.is_set() and self._next_event(last_sequence) is None:
                        break
                    self._new_event.clear()
                    if self._next_event(last_sequence) is None and not self._done.is_set():
                        await self._new_event.wait()
                    continue
                last_sequence = event.sequence
                self._last_delivered_sequence = last_sequence
                yield event
        finally:
            await self.manager._release_consumer(self)

    def _next_event(self, after_sequence: int) -> RunEvent | None:
        for event in self._events:
            if event.sequence > after_sequence:
                return event
        return None

    async def cancel(self) -> bool:
        return await self.manager.cancel(self)

    async def wait(self, timeout: float | None = None) -> RunResult:
        return await self.manager.wait_result(self, timeout)

    def release(self) -> None:
        self.manager.release(self)

    async def retry_cleanup(self) -> bool:
        return await self.manager.retry_cleanup(self)


class RuntimeManager:
    def __init__(
        self,
        config: RuntimeConfig,
        adapter_factories: Mapping[str, AdapterFactory],
        environment_factories: Mapping[str, EnvironmentFactory],
    ) -> None:
        self.config = config
        self.adapter_factories = dict(adapter_factories)
        self.environment_factories = dict(environment_factories)
        self._runs: dict[str, RunHandle] = {}
        self._lock = asyncio.Lock()
        self._reaper_task: asyncio.Task[None] | None = None
        self._closed = False

    async def submit(self, request: RunRequest) -> RunHandle:
        if self._closed:
            raise RuntimeValidationError("runtime manager is closed")
        import uuid

        run_id = uuid.uuid4().hex
        adapter_factory = self.adapter_factories.get(request.adapter)
        environment_factory = self.environment_factories.get(request.environment)
        if adapter_factory is None or environment_factory is None:
            raise CapabilityUnsupported("unknown adapter or environment")

        adapter = adapter_factory(self.config)
        plugin = environment_factory(self.config)
        await self._validate(request, adapter, plugin)

        handle = RunHandle(self, run_id, request)
        handle._task = asyncio.create_task(
            self._execute(handle), name=f"runtime-run-{run_id[:12]}"
        )
        async with self._lock:
            self._runs[run_id] = handle
        self._ensure_reaper()
        logger.info(
            "runtime run submitted",
            extra={
                "run_id": run_id,
                "request_id": request.request_id,
                "cli_id": adapter.name,
                "resource_id": None,
            },
        )
        return handle

    async def cancel(self, handle: RunHandle) -> bool:
        self._assert_owned(handle)
        if handle._finalized:
            return False
        won = self._register_end(handle, FinalStatus.CANCELLED, "cancel_requested")
        if won:
            handle._cancel_requested = True
            handle._stop_event.set()
            logger.info(
                "runtime cancellation requested",
                extra={"run_id": handle.run_id, "request_id": handle.request.request_id},
            )
        return won

    async def wait_result(self, handle: RunHandle, timeout: float | None = None) -> RunResult:
        self._assert_owned(handle)
        await asyncio.wait_for(handle._done.wait(), timeout=timeout)
        assert handle._result is not None
        return handle._result

    def release(self, handle: RunHandle) -> None:
        self._assert_owned(handle)
        if not handle._finalized:
            raise RuntimeValidationError("cannot release a running handle")
        if not handle._reclaimable:
            raise RuntimeValidationError(
                "cleanup not confirmed; call retry_cleanup or close the runtime first"
            )
        self._runs.pop(handle.run_id, None)
        handle._released = True

    async def retry_cleanup(self, handle: RunHandle) -> bool:
        self._assert_owned(handle)
        if not handle._finalized:
            raise RuntimeValidationError("cannot retry cleanup for a running handle")
        if handle._reclaimable:
            return True
        confirmed = await self._attempt_cleanup(handle)
        if confirmed and handle._result is not None:
            handle._result = replace(
                handle._result,
                cleanup_confirmed=True,
                error_message="cleanup confirmed after retry",
            )
            handle._reclaimable = True
            logger.info(
                "runtime cleanup confirmed on retry",
                extra={
                    "run_id": handle.run_id,
                    "request_id": handle.request.request_id,
                    "resource_id": handle._resource_id,
                },
            )
        return confirmed

    async def _attempt_cleanup(self, handle: RunHandle) -> bool:
        plugin = handle._cleanup_plugin
        process = handle._cleanup_process
        if plugin is None or process is None:
            return handle._result is not None and handle._result.resource_id is None
        stopped = await plugin.stop(
            process, self.config.stop_grace_seconds, self.config.force_grace_seconds
        )
        cleaned = await plugin.cleanup(process)
        return bool(stopped and cleaned)

    async def close(self) -> dict[str, Any]:
        self._closed = True
        if self._reaper_task is not None:
            self._reaper_task.cancel()
            await asyncio.gather(self._reaper_task, return_exceptions=True)
        handles = list(self._runs.values())
        for handle in handles:
            if not handle._finalized:
                await self.cancel(handle)
        if handles:
            await asyncio.gather(
                *(h._task for h in handles if h._task is not None),
                return_exceptions=True,
            )
        for handle in handles:
            if handle._finalized and not handle._reclaimable:
                await self._attempt_cleanup(handle)
        unconfirmed = [
            h._resource_id or h.run_id
            for h in handles
            if not h._reclaimable or not h._result or not h._result.cleanup_confirmed
        ]
        self._runs.clear()
        return {
            "stopped_runs": len(handles),
            "unconfirmed_resources": unconfirmed,
        }

    def self_check(self) -> dict[str, Any]:
        return {
            "adapters": sorted(self.adapter_factories),
            "environments": sorted(self.environment_factories),
            "default_adapter": self.config.adapter_name,
            "default_environment": self.config.environment_name,
            "workspace_root": str(self.config.workspace_root),
            "isolation_note": "local has no isolation; docker is not a hardened boundary",
            "request_id_kept": "runtime logs keep request_id when supplied by caller",
        }

    async def async_self_check(self) -> dict[str, Any]:
        report = self.self_check()
        checks: dict[str, Any] = {}
        for name, factory in self.environment_factories.items():
            plugin = factory(self.config)
            check = (
                await plugin.async_self_check()
                if hasattr(plugin, "async_self_check")
                else plugin.self_check()
            )
            checks[name] = {
                "registered": check.registered,
                "available": check.available,
                "config_valid": check.config_valid,
                "external_dependency": check.external_dependency,
                "detail": check.detail,
            }
        report["environment_checks"] = checks
        claude = self.config.claude_program
        installed = shutil.which(claude) is not None
        version: str | None = None
        if installed:
            try:
                completed = subprocess.run(
                    [claude, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if completed.returncode == 0 and completed.stdout.strip():
                    version = completed.stdout.strip().splitlines()[0][:120]
            except (OSError, subprocess.SubprocessError):
                version = None
        report["real_cli"] = {
            "claude_program": claude,
            "installed": installed,
            "version": version,
            "real_run_verified": False,
            "note": "version check only; real model invocation requires user authorization and cost scope",
        }
        report["model_gateway"] = {
            "configured": bool(self.config.claude_base_url),
            "auth_env_key": (
                self.config.claude_auth_env_key if self.config.claude_base_url else None
            ),
            "token_present": (
                bool(os.environ.get(self.config.claude_auth_env_key))
                if self.config.claude_base_url
                else False
            ),
            "default_model": self.config.claude_default_model or None,
            "model_aliases": sorted(self.config.model_aliases),
            "note": "gateway holds provider API keys; CLI receives only the gateway token",
        }
        return report

    async def _validate(
        self, request: RunRequest, adapter: AgentAdapter, plugin: EnvironmentPlugin
    ) -> None:
        if not request.goal.strip():
            raise RuntimeValidationError("goal must not be empty")
        if not 0 < request.timeout_seconds <= self.config.timeout_seconds:
            raise RuntimeValidationError("timeout_seconds is outside allowed range")
        payload_size = len(request.goal.encode("utf-8")) + sum(
            len(item.encode("utf-8")) for item in request.context_materials
        )
        if payload_size > MAX_INPUT_BYTES:
            raise RuntimeValidationError("goal and context materials are too large")
        if not adapter.capabilities.name == request.adapter:
            raise CapabilityUnsupported("adapter capability name mismatch")
        if request.model_id:
            if not adapter.capabilities.supports_model_id:
                raise CapabilityUnsupported("adapter does not support model_id")
            if request.model_id not in self.config.allowed_model_ids:
                raise CapabilityUnsupported("model_id is not in the server allowlist")
        if request.session_ref and not (
            adapter.capabilities.supports_session_resume
            and plugin.capabilities.supports_session_resume
        ):
            raise CapabilityUnsupported("session resume is not supported in this environment")
        if request.context_materials and not adapter.capabilities.supports_context_materials:
            raise CapabilityUnsupported("adapter does not support context materials")
        plugin.validate_workspace(Path(request.workspace))
        check = (
            await plugin.async_self_check()
            if hasattr(plugin, "async_self_check")
            else plugin.self_check()
        )
        if not check.ok:
            raise PluginUnavailable(f"{request.environment}: {check.detail}")
        if request.adapter == "claude" and shutil.which(self.config.claude_program) is None:
            raise PluginUnavailable("configured Claude CLI program is not installed")
        if request.adapter == "claude" and self.config.claude_base_url:
            if not os.environ.get(self.config.claude_auth_env_key):
                raise PluginUnavailable(
                    f"gateway token is missing in {self.config.claude_auth_env_key}"
                )

    async def _claim_consumer(self, handle: RunHandle) -> None:
        self._assert_owned(handle)
        async with self._lock:
            if handle._consumer_count >= 1:
                raise ConsumerConflict("only one event consumer is allowed per run")
            handle._consumer_count += 1

    async def _release_consumer(self, handle: RunHandle) -> None:
        async with self._lock:
            handle._consumer_count = max(0, handle._consumer_count - 1)

    def _assert_owned(self, handle: RunHandle) -> None:
        if handle.is_released or self._runs.get(handle.run_id) is not handle:
            raise RuntimeValidationError("run does not exist or has been reclaimed")

    async def _execute(self, handle: RunHandle) -> None:
        request = handle.request
        adapter = self.adapter_factories[request.adapter](self.config)
        plugin = self.environment_factories[request.environment](self.config)
        handle._adapter = adapter
        process: ProcessHandle | None = None
        drain_task: asyncio.Task[int | None] | None = None
        timeout_task: asyncio.Task[None] | None = None
        stop_wait: asyncio.Task[bool] | None = None

        try:
            async with self._lock:
                handle._state = RunState.STARTING
            if handle._cancel_requested:
                await self._finalize(
                    handle, FinalStatus.CANCELLED, None, None, None,
                    "cancel_requested", "cancelled before launch", None, True, None,
                    "no_process_created",
                )
                return

            try:
                spec = adapter.prepare_launch(request, handle.run_id, request.environment)
                handle._launch_spec = spec
            except Exception as exc:  # noqa: BLE001 - converted to runtime failure
                await self._fail_before_launch(handle, "adapter_error", exc)
                return
            self._log_launch(handle, spec, adapter, plugin)

            try:
                process = await plugin.start(spec, handle.run_id)
            except Exception as exc:  # noqa: BLE001 - converted to runtime failure
                await self._fail_before_launch(handle, "start_failed", exc)
                return
            handle._resource_id = process.resource_id
            handle._cleanup_plugin = plugin
            handle._cleanup_process = process
            if handle._cancel_requested:
                self._register_end(handle, FinalStatus.CANCELLED, "cancel_requested")

            async with self._lock:
                handle._state = RunState.RUNNING
                handle._started_at = utc_now()
            await self._emit(handle, EventType.STARTED)

            timeout_task = asyncio.create_task(self._watch_timeout(handle))
            drain_task = asyncio.create_task(self._drain(handle, adapter, plugin, process))
            stop_wait = asyncio.create_task(handle._stop_event.wait())
            done, _ = await asyncio.wait(
                {drain_task, stop_wait}, return_when=asyncio.FIRST_COMPLETED
            )
            if stop_wait in done:
                await self._stop_and_cleanup(handle, plugin, process, drain_task, adapter)
            else:
                exit_code = drain_task.result()
                await self._finish_from_exit(handle, adapter, exit_code, plugin, process)

        except asyncio.CancelledError:
            if process is not None:
                await self._stop_and_cleanup(handle, plugin, process, drain_task, adapter)
            raise
        except Exception as exc:  # noqa: BLE001 - converted to runtime failure
            if process is None:
                await self._fail_before_launch(handle, "internal_error", exc)
            else:
                await self._stop_and_cleanup(handle, plugin, process, drain_task, adapter)
        finally:
            for task in (timeout_task, stop_wait, drain_task):
                if task is not None and not task.done():
                    task.cancel()
            if not handle._finalized:
                await self._finalize(
                    handle,
                    handle._end_reason or FinalStatus.FAILED,
                    None,
                    None,
                    None,
                    handle._end_category or "internal_error",
                    "runtime ended without a result",
                    handle._resource_id,
                    True,
                    None,
                    "runtime_ended_without_result",
                )

    async def _drain(
        self,
        handle: RunHandle,
        adapter: AgentAdapter,
        plugin: EnvironmentPlugin,
        process: ProcessHandle,
    ) -> int | None:
        poisoned = False
        async for stream, chunk in plugin.stream(process):
            if poisoned:
                continue
            try:
                parsed = adapter.feed(stream, chunk)
            except Exception as exc:  # noqa: BLE001 - protocol failure
                poisoned = True
                logger.warning(
                    "CLI protocol error",
                    extra={"run_id": handle.run_id, "error_category": "protocol_error"},
                )
                self._register_end(handle, FinalStatus.FAILED, "protocol_error")
                handle._stop_event.set()
                await self._emit(
                    handle,
                    EventType.ERROR,
                    error_category="protocol_error",
                    text=f"CLI protocol error: {type(exc).__name__}",
                )
                continue
            for item in parsed:
                await self._apply_parsed(handle, item)
        return await plugin.wait(process)

    async def _apply_parsed(self, handle: RunHandle, item: ParsedEvent) -> None:
        if item.kind == "output":
            await self._emit(handle, EventType.OUTPUT, text=item.text, stream=item.stream)
            return
        if item.kind == "usage":
            if handle._result is None and item.usage is not None:
                await self._emit(handle, EventType.USAGE, usage=item.usage)
            return
        if item.kind == "result":
            handle._result_text = item.result_text
            handle._session_ref = item.session_ref
            handle._usage = item.usage
            if item.is_error:
                self._register_end(handle, FinalStatus.FAILED, "result_error")
                handle._stop_event.set()
            return
        if item.kind == "error":
            category = item.error_category or "cli_error"
            await self._emit(
                handle,
                EventType.ERROR,
                error_category=category,
                text=item.error_message,
                stream=item.stream,
            )
            if category != "display_truncated":
                self._register_end(handle, FinalStatus.FAILED, category)
                handle._stop_event.set()

    async def _watch_timeout(self, handle: RunHandle) -> None:
        try:
            await asyncio.sleep(handle.request.timeout_seconds)
        except asyncio.CancelledError:
            return
        if not handle._finalized:
            won = self._register_end(handle, FinalStatus.TIMED_OUT, "timeout")
            if won:
                handle._stop_event.set()
                logger.info(
                    "runtime timeout reached",
                    extra={"run_id": handle.run_id, "request_id": handle.request.request_id},
                )

    async def _stop_and_cleanup(
        self,
        handle: RunHandle,
        plugin: EnvironmentPlugin,
        process: ProcessHandle,
        drain_task: asyncio.Task[int | None] | None,
        adapter: AgentAdapter,
    ) -> None:
        async with self._lock:
            handle._state = RunState.STOPPING
        stopped = await plugin.stop(
            process, self.config.stop_grace_seconds, self.config.force_grace_seconds
        )
        if drain_task is not None:
            try:
                await asyncio.wait_for(
                    drain_task,
                    timeout=self.config.stop_grace_seconds
                    + self.config.force_grace_seconds
                    + 2,
                )
            except (TimeoutError, asyncio.CancelledError):
                drain_task.cancel()
                await asyncio.gather(drain_task, return_exceptions=True)
        cleaned = await plugin.cleanup(process)
        confirmed = bool(stopped and cleaned)
        reason = handle._end_reason or FinalStatus.CANCELLED
        category = handle._end_category
        if not confirmed:
            reason = FinalStatus.FAILED
            category = "cleanup_unconfirmed"
            logger.error(
                "runtime cleanup unconfirmed",
                extra={
                    "run_id": handle.run_id,
                    "request_id": handle.request.request_id,
                    "resource_id": handle._resource_id,
                    "error_category": "cleanup_unconfirmed",
                },
            )
        stop_exit_code: int | None = None
        stop_exit_info: str | None = None
        try:
            stop_exit_code = await asyncio.wait_for(plugin.wait(process), timeout=0.2)
        except TimeoutError:
            stop_exit_info = "exit_code_not_available_after_stop"
        except Exception as exc:  # noqa: BLE001 - record why exit code is unavailable
            stop_exit_info = f"exit_code_unavailable:{type(exc).__name__}"
        if not confirmed:
            stop_exit_info = "cleanup_unconfirmed"
        elif stop_exit_code is not None:
            stop_exit_info = None

        result_text: str | None = None
        usage: Usage | None = None
        session_ref: str | None = None
        if confirmed and reason == FinalStatus.FAILED and category == "protocol_error":
            try:
                finish = adapter.finish(None)
                if finish.result_text:
                    result_text = finish.result_text
            except Exception:  # noqa: BLE001 - final status already decided
                pass
        await self._finalize(
            handle,
            reason,
            result_text,
            usage,
            session_ref,
            category,
            "resource stop or cleanup was not confirmed" if not confirmed else None,
            handle._resource_id,
            confirmed,
            stop_exit_code,
            stop_exit_info,
        )

    async def _finish_from_exit(
        self,
        handle: RunHandle,
        adapter: AgentAdapter,
        exit_code: int | None,
        plugin: EnvironmentPlugin,
        process: ProcessHandle,
    ) -> None:
        try:
            finish = adapter.finish(exit_code)
        except Exception as exc:  # noqa: BLE001 - protocol failure
            self._register_end(handle, FinalStatus.FAILED, "protocol_error")
            finish = ParsedEvent(
                kind="error",
                error_category="protocol_error",
                error_message=f"adapter finish failed: {type(exc).__name__}",
            )
        if finish.kind == "result":
            reason = FinalStatus.SUCCEEDED
            category = None
        else:
            reason = FinalStatus.FAILED
            category = finish.error_category or "cli_error"
        self._register_end(handle, reason, category)
        cleaned = await plugin.cleanup(process)
        actual = handle._end_reason or reason
        if actual != reason:
            category = handle._end_category or category
        await self._finalize(
            handle,
            actual,
            finish.result_text if actual == FinalStatus.SUCCEEDED else None,
            finish.usage if actual == FinalStatus.SUCCEEDED else None,
            finish.session_ref if actual == FinalStatus.SUCCEEDED else None,
            category,
            finish.error_message if actual == FinalStatus.FAILED else None,
            handle._resource_id,
            cleaned,
            exit_code,
            None if exit_code is not None else "exit_code_not_reported_by_environment",
        )

    async def _fail_before_launch(
        self, handle: RunHandle, category: str, exc: BaseException
    ) -> None:
        self._register_end(handle, FinalStatus.FAILED, category)
        await self._emit(
            handle,
            EventType.ERROR,
            error_category=category,
            text=f"{type(exc).__name__}: {str(exc)[:200]}",
        )
        await self._finalize(
            handle,
            handle._end_reason or FinalStatus.FAILED,
            None,
            None,
            None,
            handle._end_category or category,
            f"{type(exc).__name__}: {str(exc)[:200]}",
            None,
            True,
            None,
            "no_process_created",
        )

    def _register_end(
        self, handle: RunHandle, reason: FinalStatus, category: str | None
    ) -> bool:
        if handle._end_reason is not None:
            return False
        handle._end_reason = reason
        handle._end_category = category
        return True

    def _append(self, handle: RunHandle, event_type: EventType, **fields: Any) -> RunEvent:
        handle._sequence += 1
        event = RunEvent(
            run_id=handle.run_id,
            sequence=handle._sequence,
            type=event_type,
            timestamp=utc_now(),
            **fields,
        )
        handle._events.append(event)
        handle._new_event.set()
        return event

    async def _emit(self, handle: RunHandle, event_type: EventType, **fields: Any) -> None:
        if handle._finalized:
            return
        if event_type == EventType.OUTPUT and fields.get("text"):
            size = len(str(fields["text"]).encode("utf-8"))
            if handle._display_bytes + size > self.config.event_buffer_bytes:
                if not handle._truncation_notified:
                    handle._truncation_notified = True
                    self._append(
                        handle,
                        EventType.ERROR,
                        error_category="display_truncated",
                        text="display buffer exceeded; later output discarded",
                    )
                return
            handle._display_bytes += size
        self._append(handle, event_type, **fields)

    async def _finalize(
        self,
        handle: RunHandle,
        status: FinalStatus,
        result_text: str | None,
        usage: Usage | None,
        session_ref: str | None,
        error_category: str | None,
        error_message: str | None,
        resource_id: str | None,
        cleanup_confirmed: bool,
        exit_code: int | None,
        exit_info: str | None = None,
    ) -> RunResult:
        if handle._finalized and handle._result is not None:
            return handle._result
        async with self._lock:
            if handle._finalized and handle._result is not None:
                return handle._result
            handle._state = RunState(status.value)
            result = RunResult(
                run_id=handle.run_id,
                status=status,
                text=result_text,
                started_at=handle._started_at,
                ended_at=utc_now(),
                session_ref=session_ref,
                usage=usage,
                error_category=error_category,
                error_message=error_message,
                resource_id=resource_id or handle._resource_id,
                cleanup_confirmed=cleanup_confirmed,
                exit_code=exit_code,
                exit_info=exit_info,
            )
            handle._result = result
            handle._finalized = True
            handle._finalized_at = time.monotonic()
            handle._reclaimable = cleanup_confirmed
        await self._emit_finished(handle, result)
        logger.info(
            "runtime run finished",
            extra={
                "run_id": handle.run_id,
                "request_id": handle.request.request_id,
                "status": status.value,
                "error_category": error_category,
                "resource_id": resource_id or handle._resource_id,
            },
        )
        return result

    async def _emit_finished(self, handle: RunHandle, result: RunResult) -> None:
        self._append(
            handle,
            EventType.FINISHED,
            final_status=result.status,
            result_text=result.text,
        )
        handle._done.set()

    def _log_launch(
        self,
        handle: RunHandle,
        spec: LaunchSpec,
        adapter: AgentAdapter,
        plugin: EnvironmentPlugin,
    ) -> None:
        logger.info(
            "runtime launch prepared",
            extra={
                "run_id": handle.run_id,
                "request_id": handle.request.request_id,
                "cli_id": adapter.name,
                "resource_id": plugin.name,
            },
        )

    def _ensure_reaper(self) -> None:
        if self._reaper_task is None:
            self._reaper_task = asyncio.create_task(self._reap(), name="runtime-reaper")

    async def _reap(self) -> None:
        while True:
            await asyncio.sleep(self.config.reaper_interval_seconds)
            now = time.monotonic()
            stale = [
                handle
                for handle in list(self._runs.values())
                if handle._finalized
                and handle._reclaimable
                and handle._finalized_at is not None
                and now - handle._finalized_at >= self.config.retention_seconds
            ]
            for handle in stale:
                self._runs.pop(handle.run_id, None)
                handle._released = True


__all__ = ["EnvironmentFactory", "AdapterFactory", "RunHandle", "RuntimeManager"]
