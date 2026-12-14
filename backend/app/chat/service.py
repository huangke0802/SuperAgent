"""Chat service: turns, the single Runtime reader per turn, stop and saving.

The service owns every background turn. Only the background task reads Runtime
events; an SSE response just reads from a bounded display channel, so closing
the page never cancels the CLI and never adds a second reader.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from ..admission.contracts import (
    AdmissionBlocked,
    AdmissionDecision,
    AdmissionRequest,
    RunKind,
)
from ..admission.service import AdmissionService
from ..auth.context import identity_for
from ..connectors.injection import allowed_connector_ids, build_injection
from ..core.config import Settings, settings
from ..db import session as db_session
from ..db.models import utc_now
from ..mcp.cli import RunCliConfig, mcp_env
from ..mcp.config import (
    CONFIRM_TOOLS,
    DISCUSSION_TOOLS,
    McpConfig,
    mcp_config_from,
)
from ..mcp.errors import DraftError
from ..mcp.storage import (
    GrantContext,
    bind_grant_run,
    get_draft,
    issue_grant,
    revoke_all_active,
    revoke_grant,
)
from ..models.runtime_env import resolve_runtime_selection
from ..runtime.adapters import ADAPTER_FACTORIES
from ..runtime.config import RuntimeConfig
from ..runtime.contracts import EventType, RunEvent, RunRequest, RunResult, Usage
from ..runtime.environments import ENVIRONMENT_FACTORIES
from ..runtime import errors as runtime_errors
from ..runtime.manager import RunHandle, RuntimeManager
from .config import ChatConfig
from .errors import ChatError, session_busy
from .events import EventChannel
from .storage import (
    TurnOutcome,
    TurnRecord,
    begin_turn,
    create_session,
    get_session,
    iso,
    attach_runtime,
    list_sessions,
    load_messages,
    mark_running,
    mark_submitted,
    save_connector_scope,
    message_payload,
    recover_interrupted,
    rename_session,
    set_archived,
    soft_delete_session,
    append_trace_events,
    load_trace,
    resume_environment_key,
    safe_category,
    safe_message,
    save_final,
    TraceRecord,
    session_payload,
)
from .usage import UsageTotal, aggregate_usage

logger = logging.getLogger("superagent.chat")


def chat_config_from(settings: Settings, runtime_config: RuntimeConfig) -> ChatConfig:
    adapter = runtime_config.adapter_name
    environment = runtime_config.environment_name
    # Resume is only possible when both the CLI and the environment support it.
    resume_supported = bool(
        ADAPTER_FACTORIES[adapter](runtime_config).capabilities.supports_session_resume
        and ENVIRONMENT_FACTORIES[environment](runtime_config).capabilities.supports_session_resume
    )
    allowed_models = sorted(runtime_config.allowed_model_ids)
    return ChatConfig(
        default_identity_id=settings.chat_identity_id,
        agent_id=settings.chat_agent_id,
        default_title=settings.chat_default_title,
        max_message_bytes=settings.chat_max_message_bytes,
        max_reply_bytes=settings.chat_max_reply_bytes,
        save_max_attempts=settings.chat_save_max_attempts,
        adapter=adapter,
        environment=environment,
        timeout_seconds=runtime_config.timeout_seconds,
        # One allow-listed model can be fixed server-side; the browser never sends one.
        model_id=allowed_models[0] if len(allowed_models) == 1 else None,
        permission_mode=runtime_config.claude_permission_mode,
        workspace_root=runtime_config.workspace_root,
        resume_supported=resume_supported,
        cli_env_key=resume_environment_key(adapter, environment, runtime_config.workspace_root),
    )


class ActiveTurn:
    """One in-flight send: its display channel, its Runtime handle and its stop state."""

    def __init__(self, session_id: str, max_events: int, max_bytes: int) -> None:
        self.session_id = session_id
        self.run_id: str | None = None
        self.record: TurnRecord | None = None
        self.channel = EventChannel(max_events, max_bytes)
        self.handle: RunHandle | None = None
        self.cancel_requested = False
        self.cancel_sent = False
        self.error_published = False
        self.done = False
        self.trace_buffer: list[TraceRecord] = []
        self.ready = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        # MCP access is bound to this run and revoked when the run ends.
        self.mcp_token: str | None = None
        self.mcp_grant: GrantContext | None = None
        self.mcp_tools: tuple[str, ...] = ()
        self.mcp_draft_id: str | None = None
        self.mcp_context: str | None = None
        self.mcp_config: RunCliConfig | None = None
        # The external connectors granted to this run: ids, versions and tools.
        self.connector_scope: tuple[dict[str, Any], ...] = ()
        # Admission facts live with the turn so the final save can settle once.
        self.admission: AdmissionDecision | None = None
        self.admission_principal: Any | None = None


class _Collector:
    """Accumulates reply text in memory with a hard byte limit."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.parts: list[str] = []
        self.size = 0
        self.truncated = False
        self.usage_reports: list[Usage] = []
        self.error: tuple[str, str] | None = None

    def append(self, text: str) -> tuple[str | None, bool]:
        """Return the delta to display and whether the limit was just reached."""
        if not text or self.truncated:
            return None, False
        raw = text.encode("utf-8")
        if self.size + len(raw) > self.limit:
            # Deliver what still fits, cut on a character boundary, then stop.
            room = self.limit - self.size
            piece = raw[:room].decode("utf-8", "ignore") if room > 0 else ""
            self.parts.append(piece)
            self.size += len(piece.encode("utf-8"))
            self.truncated = True
            return piece or None, True
        self.parts.append(text)
        self.size += len(raw)
        return text, False

    @property
    def text(self) -> str:
        return "".join(self.parts)


def _clip(text: str, limit: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False
    return raw[:limit].decode("utf-8", "ignore"), True


def _naive(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _failed(
    run_id: str,
    category: str,
    *,
    text: str = "",
    ended_at: datetime | None = None,
) -> TurnOutcome:
    return TurnOutcome(
        run_id=run_id,
        status="failed",
        text=text,
        truncated=False,
        error_category=category,
        error_message=safe_message(category),
        session_ref=None,
        runtime_run_id=None,
        started_at=None,
        ended_at=ended_at or utc_now(),
        usage=UsageTotal(aggregation="unknown"),
        resource_ref=None,
    )


class ChatService:
    def __init__(
        self,
        cfg: ChatConfig,
        runtime: RuntimeManager,
        *,
        sse_queue_events: int = 256,
        sse_queue_bytes: int = 1024 * 1024,
        heartbeat_seconds: float = 15.0,
        mcp_cfg: McpConfig | None = None,
        admission: AdmissionService | None = None,
    ) -> None:
        self.cfg = cfg
        self.runtime = runtime
        self.mcp_cfg = mcp_cfg or mcp_config_from(settings)
        self.admission = admission or AdmissionService()
        self.heartbeat_seconds = heartbeat_seconds
        self._max_events = sse_queue_events
        self._max_bytes = sse_queue_bytes
        self._turns: dict[str, ActiveTurn] = {}
        # session_id -> run_id whose final save failed (single instance only)
        self._save_failed: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._save_fn = save_final

    # ----- lifecycle -----------------------------------------------------

    async def start(self) -> dict[str, int] | None:
        """Mark runs left pending/running by an earlier process; never re-run them."""
        try:
            return await asyncio.to_thread(self._recover)
        except Exception as exc:  # noqa: BLE001 - report, but let the service start
            logger.error(
                "chat startup recovery failed",
                extra={"error_type": type(exc).__name__, "error_category": "service_interrupted"},
            )
            return None

    async def shutdown(self) -> None:
        tasks = [
            turn.task
            for turn in self._turns.values()
            if turn.task is not None and not turn.task.done()
        ]
        tasks.extend(task for task in self._tasks if not task.done())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for turn in list(self._turns.values()):
            await self._release_mcp(turn)
        # Nothing issued by this process may survive its shutdown.
        await asyncio.to_thread(self._revoke_all_grants)

    # ----- reads and writes on a worker thread ----------------------------

    def _recover(self) -> dict[str, int]:
        with db_session.SessionLocal() as db, db.begin():
            # The old process is gone: none of its grants can be trusted.
            revoke_all_active(db)
            return recover_interrupted(db)

    @staticmethod
    def _revoke_all_grants() -> None:
        with db_session.SessionLocal() as db, db.begin():
            revoke_all_active(db)

    @staticmethod
    def _revoke_token(token: str | None) -> None:
        if token is None:
            return
        with db_session.SessionLocal() as db, db.begin():
            revoke_grant(db, token)

    @staticmethod
    def _bind_grant(grant_id: str, chat_run_id: str) -> None:
        with db_session.SessionLocal() as db, db.begin():
            bind_grant_run(db, grant_id, chat_run_id)

    async def _release_mcp(self, turn: ActiveTurn) -> None:
        token, config = turn.mcp_token, turn.mcp_config
        turn.mcp_token, turn.mcp_config = None, None
        jobs = []
        if token is not None:
            jobs.append(asyncio.to_thread(self._revoke_token, token))
        if config is not None:
            jobs.append(asyncio.to_thread(config.cleanup))
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)

    async def _abandon_turn(self, turn: ActiveTurn, record: TurnRecord | None) -> None:
        """Release a turn that failed after its DB row was already committed."""
        await self._release_mcp(turn)
        if record is not None:
            try:
                self._save(_failed(record.run_id, "internal_error"))
            except Exception:  # noqa: BLE001 - keep the original failure visible
                self._save_failed.add(turn.session_id)
        self._resolve(turn, None)

    def create_session(self) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            session = create_session(db, self.cfg)
            return {
                "session_id": session.id,
                "title": session.title,
                "status": session.status,
                "created_at": iso(session.created_at),
            }

    def list_sessions(self, include_archived: bool = False) -> list[dict[str, Any]]:
        with db_session.SessionLocal() as db:
            sessions = list_sessions(db, self.cfg, include_archived)
            return [
                session_payload(session, self._status_override(session.id))
                for session in sessions
            ]

    def rename(self, session_id: str, title: object) -> dict[str, Any]:
        if not isinstance(title, str):
            raise ChatError(422, "VALIDATION_ERROR", "标题格式不正确")
        cleaned = title.strip()
        if not cleaned or len(cleaned) > 120:
            raise ChatError(422, "VALIDATION_ERROR", "标题不能为空且不能超过 120 字符")
        with db_session.SessionLocal() as db, db.begin():
            session = rename_session(db, self.cfg, session_id, cleaned)
            return session_payload(session, self._status_override(session.id))

    def archive(self, session_id: str, archived: bool) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            session = set_archived(db, self.cfg, session_id, archived)
            return session_payload(session, self._status_override(session.id))

    def delete(self, session_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db, db.begin():
            session = soft_delete_session(db, self.cfg, session_id)
            return session_payload(session, self._status_override(session.id))

    def messages(self, session_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            session = get_session(db, self.cfg, session_id)
            rows = load_messages(db, session_id)
            head = session_payload(session, self._status_override(session.id))
            return {
                "session_id": session.id,
                "status": head["status"],
                "error": head["error"],
                "messages": [message_payload(message, usage) for message, usage in rows],
            }

    def trace(self, session_id: str, run_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            return load_trace(db, self.cfg, session_id, run_id)

    def _begin(self, session_id: str, content: str, request_id: str | None) -> TurnRecord:
        with db_session.SessionLocal() as db, db.begin():
            return begin_turn(db, self.cfg, session_id, content, request_id)

    def _mark_running(
        self, run_id: str, started_at: datetime, resource_ref: str | None
    ) -> None:
        with db_session.SessionLocal() as db, db.begin():
            mark_running(db, run_id, started_at, resource_ref)

    def _mark_submitted(self, run_id: str, submitted_at: datetime) -> None:
        with db_session.SessionLocal() as db, db.begin():
            mark_submitted(db, run_id, submitted_at)

    def _save_connector_scope(self, run_id: str, scope: list[dict[str, Any]]) -> None:
        with db_session.SessionLocal() as db, db.begin():
            save_connector_scope(db, run_id, scope)

    def _attach(self, run_id: str, handle: RunHandle) -> None:
        with db_session.SessionLocal() as db, db.begin():
            attach_runtime(db, run_id, handle.run_id, handle.resource_id)

    def _save(self, outcome: TurnOutcome) -> None:
        with db_session.SessionLocal() as db, db.begin():
            self._save_fn(db, outcome)

    def _session_status(self, session_id: str) -> dict[str, Any]:
        with db_session.SessionLocal() as db:
            session = get_session(db, self.cfg, session_id)
            return session_payload(session, self._status_override(session_id))

    def _require_session_owner(self, session_id: str) -> None:
        with db_session.SessionLocal() as db:
            get_session(db, self.cfg, session_id)

    async def _verify_session_owner(self, session_id: str) -> None:
        """Check ownership before touching any in-memory, session-keyed state."""
        await asyncio.to_thread(self._require_session_owner, session_id)

    async def verify_session_owner(self, session_id: str) -> None:
        """Public form for HTTP routes that only need the ownership check."""
        await self._verify_session_owner(session_id)

    # ----- one send -------------------------------------------------------

    async def send(self, session_id: str, content: str, request_id: str | None) -> ActiveTurn:
        """Record the send, queue `accepted`, and leave the turn ready to start."""
        await self._verify_session_owner(session_id)
        try:
            self.admission.check_text(content)
        except AdmissionBlocked as exc:
            # Nothing has been persisted yet: no user message, no assistant
            # placeholder and no Run survive a rejected input.
            raise ChatError(422, "SENSITIVE_INPUT", exc.message, exc.data) from None
        if session_id in self._save_failed:
            raise session_busy(
                "save_failed", {"code": "save_failed", "message": safe_message("save_failed")}
            )
        turn = await self._open(session_id)
        try:
            # Each chat runs in its own server-named workspace directory.
            await asyncio.to_thread(
                (self.cfg.workspace_base / session_id).mkdir, parents=True, exist_ok=True
            )
            record = await asyncio.to_thread(self._begin, session_id, content, request_id)
        except OSError:
            self._resolve(turn, None)
            raise ChatError(500, "INTERNAL_ERROR", "服务器内部错误") from None
        except BaseException:
            self._resolve(turn, None)
            raise
        self._resolve(turn, record)
        turn.channel.publish(
            "accepted",
            {
                "user_message_id": record.user_message_id,
                "assistant_message_id": record.assistant_message_id,
            },
            self._base(turn),
        )
        return turn

    @staticmethod
    def _continue_error(exc: DraftError) -> ChatError:
        """Stable JSON error codes for the draft continuation endpoint."""
        message = {
            "draft_consumed": "草案已被使用",
            "draft_expired": "草案已过期",
            "draft_not_ready": "草案尚未确认",
            "tool_not_allowed": "草案不可用于本轮继续",
        }.get(exc.code, "草案当前不可继续")
        return ChatError(exc.status_code, exc.code, message)

    def _prepare_continue(
        self, session_id: str, draft_id: str, identity_id: str
    ) -> tuple[str, GrantContext]:
        """Check draft and session state in one transaction, then issue the grant."""
        with db_session.SessionLocal() as db, db.begin():
            session = get_session(db, self.cfg, session_id)
            if session.status == "blocked":
                raise ChatError(409, "session_blocked", "会话已被阻止，暂不能继续")
            if session.status in {"running", "save_failed"}:
                raise ChatError(409, "session_busy", "会话正在生成回复，请等待结束或先停止")
            row = get_draft(db, identity_id, draft_id, session_id=session_id)
            if row.status == "consumed":
                raise DraftError(409, "draft_consumed", "草案已被使用")
            if row.status in {"pending", "confirmed"} and row.expires_at <= utc_now():
                raise DraftError(409, "draft_expired", "草案已过期")
            if row.status != "confirmed":
                raise DraftError(409, "draft_not_ready", "草案尚未确认")
            return issue_grant(
                db,
                identity_id=identity_id,
                agent_id=self.cfg.agent_id,
                session_id=session_id,
                chat_run_id="pending",
                allowed_tools=CONFIRM_TOOLS,
                draft_id=draft_id,
                ttl_seconds=self.mcp_cfg.grant_ttl_seconds,
            )

    async def continue_from_draft(
        self, session_id: str, draft_id: str, request_id: str | None
    ) -> ActiveTurn:
        """Create a new run bound to a confirmed draft; no `accepted` before checks."""
        await self._verify_session_owner(session_id)
        if session_id in self._save_failed:
            raise ChatError(409, "session_busy", "上一轮回复保存失败，已暂停发送")
        identity_id = self.cfg.identity_id
        record: TurnRecord | None = None
        try:
            turn = await self._open(session_id)
        except ChatError as exc:
            if exc.code.startswith("SESSION_"):
                raise ChatError(409, "session_busy", exc.message) from None
            raise
        try:
            await asyncio.to_thread(
                (self.cfg.workspace_base / session_id).mkdir, parents=True, exist_ok=True
            )
            token, grant = await asyncio.to_thread(
                self._prepare_continue, session_id, draft_id, identity_id
            )
            turn.mcp_token = token
            turn.mcp_grant = grant
            turn.mcp_tools = CONFIRM_TOOLS
            turn.mcp_draft_id = draft_id
            turn.mcp_context = (
                f"已确认草案 ID：{draft_id}。请调用 create_task 创建任务；"
                "不得猜测或改写草案正文，也不要在回复中输出任何凭据。"
            )
            record = await asyncio.to_thread(
                self._begin,
                session_id,
                "继续创建已确认的任务草案",
                request_id,
            )
            await asyncio.to_thread(self._bind_grant, grant.id, record.run_id)
            turn.mcp_grant = replace(grant, chat_run_id=record.run_id)
        except ChatError:
            await self._abandon_turn(turn, record)
            raise
        except DraftError as exc:
            await self._abandon_turn(turn, record)
            raise self._continue_error(exc) from None
        except OSError:
            await self._abandon_turn(turn, record)
            raise ChatError(500, "INTERNAL_ERROR", "服务器内部错误") from None
        except BaseException:
            await self._abandon_turn(turn, record)
            raise
        self._resolve(turn, record)
        turn.channel.publish(
            "accepted",
            {
                "user_message_id": record.user_message_id,
                "assistant_message_id": record.assistant_message_id,
            },
            self._base(turn),
        )
        return turn

    def start_turn(self, turn: ActiveTurn) -> None:
        """Register the background task. The service keeps the reference."""
        assert turn.run_id is not None
        task = asyncio.create_task(self._execute(turn), name=f"chat-turn-{turn.run_id}")
        turn.task = task
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    async def start_turn_safely(self, turn: ActiveTurn) -> None:
        """`start_turn`, or a saved failure if the background cannot be registered."""
        assert turn.run_id is not None
        try:
            self.start_turn(turn)
        except RuntimeError:
            await self._complete(turn, None, _failed(turn.run_id, "submit_failed"))

    def _issue_discussion_grant(
        self, identity_id: str, session_id: str, chat_run_id: str
    ) -> tuple[str, GrantContext]:
        with db_session.SessionLocal() as db, db.begin():
            return issue_grant(
                db,
                identity_id=identity_id,
                agent_id=self.cfg.agent_id,
                session_id=session_id,
                chat_run_id=chat_run_id,
                allowed_tools=DISCUSSION_TOOLS,
                draft_id=None,
                ttl_seconds=self.mcp_cfg.grant_ttl_seconds,
            )

    async def _prepare_mcp_run(
        self, turn: ActiveTurn, record: TurnRecord, identity_id: str
    ) -> dict[str, str]:
        """One grant per run; its plaintext is only ever placed in extra_env."""
        if turn.mcp_token is None:
            token, grant = await asyncio.to_thread(
                self._issue_discussion_grant, identity_id, turn.session_id, turn.run_id
            )
            turn.mcp_token = token
            turn.mcp_grant = grant
            turn.mcp_tools = DISCUSSION_TOOLS
        # The external connectors of lesson 13 join the internal MCP server in
        # the same configuration file; the internal namespace is never replaced.
        injection = await asyncio.to_thread(
            build_injection,
            record.workspace,
            identity_id,
            identity_id,
            allowed_connector_ids(settings, "chat"),
            public_url=self.mcp_cfg.public_url,
            settings=settings,
        )
        turn.mcp_config = injection.config
        turn.connector_scope = injection.scope
        env = mcp_env(turn.mcp_token, self.mcp_cfg.public_url, turn.mcp_tools)
        env.update(injection.env)
        return env

    async def _execute(self, turn: ActiveTurn) -> None:
        record = turn.record
        assert record is not None and turn.run_id is not None
        collector = _Collector(self.cfg.max_reply_bytes)
        handle: RunHandle | None = None
        try:
            # A background turn without a binding keeps the original server-side
            # CLI configuration; the browser never supplies model data.
            identity_id = identity_for(self.cfg.default_identity_id)
            selection = (
                await asyncio.to_thread(
                    resolve_runtime_selection,
                    identity_id,
                    session_id=turn.session_id,
                    workspace=record.workspace,
                )
                if identity_id
                else None
            )
            bound = selection is not None and selection.cli_key != "local"
            request = RunRequest(
                goal=record.content,
                workspace=record.workspace,
                adapter=selection.adapter if bound else self.cfg.adapter,
                environment=self.cfg.environment,
                timeout_seconds=min(
                    self.cfg.timeout_seconds, self.runtime.config.timeout_seconds
                ),
                session_ref=record.session_ref,
                model_id=(selection.model_id if bound else None) or self.cfg.model_id,
                request_id=record.request_id,
                extra_env=selection.extra_env if bound else {},
                allowed_model_ids=(
                    list(selection.allowed_model_ids) if bound and selection.allowed_model_ids else None
                ),
                cli_key=selection.cli_key if bound else "local",
                config_home=selection.config_home if bound else None,
                provider_env_ref=selection.provider_env_ref if bound else None,
            )
            try:
                principal = self.admission.principal_for(identity_id)
                decision = await asyncio.to_thread(
                    self.admission.admit,
                    AdmissionRequest(
                        principal=principal,
                        run_kind=RunKind.CHAT,
                        platform_run_id=record.run_id,
                        text=record.content,
                        task_type="chat",
                        requested_model=request.model_id,
                        session_binding=record.session_ref,
                        request_id=record.run_id,
                    ),
                )
            except AdmissionBlocked as exc:
                logger.warning(
                    "chat run blocked at admission",
                    extra={
                        "run_id": record.run_id,
                        "error_code": exc.code,
                        "error_category": "admission_blocked",
                    },
                )
                turn.channel.publish(
                    "error",
                    {"code": exc.code, "message": exc.message},
                    self._base(turn),
                )
                await self._complete(turn, None, _failed(turn.run_id, "admission_blocked"))
                return
            turn.admission = decision
            turn.admission_principal = principal
            try:
                env = await self._prepare_mcp_run(turn, record, identity_id)
            except Exception:  # noqa: BLE001 - no token means no uncontrolled MCP access
                await self._complete(
                    turn, None, _failed(turn.run_id, "submit_failed")
                )
                return
            if turn.connector_scope:
                # The granted scope is a fact of this run, not a promise for
                # the next one.
                await self._retry(
                    turn.run_id,
                    "connector_scope",
                    lambda: self._save_connector_scope(turn.run_id, list(turn.connector_scope)),
                )
            materials = list(request.context_materials)
            if turn.mcp_context:
                materials.append(turn.mcp_context)
            request = replace(request, extra_env={**request.extra_env, **env}, context_materials=tuple(materials))
            # Write-ahead: the run is handed over only once the database says so.
            # Otherwise a restart could not tell it from a run whose CLI is alive.
            submitted = await self._retry(
                turn.run_id, "submitted", lambda: self._mark_submitted(turn.run_id, utc_now())
            )
            if not submitted:
                await self._complete(turn, None, _failed(turn.run_id, "save_failed"))
                return
            try:
                handle = await self.runtime.submit(request)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - startup failure: pending -> failed
                outcome = self._submit_failure(turn.run_id, exc)
                logger.warning(
                    "chat run could not start",
                    extra={"run_id": turn.run_id, "error_category": outcome.error_category},
                )
                turn.channel.publish(
                    "error",
                    {"code": outcome.error_category, "message": outcome.error_message},
                    self._base(turn),
                )
                await self._complete(turn, None, outcome)
                return
            await self._publish_handle(turn, handle)
            # The Runtime's own id is associated now; the run stays `pending`
            # until the CLI reports that it has started.
            await self._retry(
                turn.run_id, "attached", lambda: self._attach(turn.run_id, handle)
            )

            try:
                async for event in handle.events():
                    await self._on_event(turn, event, collector)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the final result is still awaited
                logger.warning(
                    "chat event consumer failed",
                    extra={"run_id": turn.run_id, "error_type": type(exc).__name__},
                )
            result = await handle.wait()
            await self._complete(turn, handle, self._outcome(turn.run_id, result, collector))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never leave a run pending
            logger.error(
                    "chat turn crashed",
                    extra={
                        "run_id": turn.run_id,
                        "error_type": type(exc).__name__,
                        "error_category": "internal_error",
                    },
            )
            try:
                await self._complete(turn, handle, self._submit_failure(turn.run_id, exc))
            except Exception:  # noqa: BLE001 - database may be down; restart marks it
                logger.error("chat turn could not save its failure", extra={"run_id": turn.run_id})

    @staticmethod
    def _trace_usage(usage: Usage | None) -> dict[str, Any]:
        if usage is None:
            return {}
        values = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
            "cost_usd": usage.cost_usd,
            "source": usage.source,
            "cumulative": usage.cumulative,
        }
        return {key: value for key, value in values.items() if value is not None}

    def _trace_record(self, run_id: str, event: RunEvent) -> TraceRecord:
        if event.type is EventType.TRACE:
            trace = dict(event.trace or {}) or {"kind": "trace"}
        elif event.type is EventType.STARTED:
            trace = {"kind": "runtime.started"}
        elif event.type is EventType.OUTPUT:
            trace = {"kind": "output", "bytes": len((event.text or "").encode("utf-8"))}
            if event.stream:
                trace["stream"] = event.stream
        elif event.type is EventType.USAGE:
            trace = {"kind": "usage", **self._trace_usage(event.usage)}
        elif event.type is EventType.ERROR:
            category = safe_category(event.error_category)
            trace = {"kind": "runtime.error", "category": category}
        elif event.type is EventType.FINISHED:
            trace = {"kind": "runtime.finished"}
            if event.final_status is not None:
                trace["status"] = event.final_status.value
        else:
            trace = {"kind": event.type.value}
        return TraceRecord(
            run_id=run_id,
            sequence=event.sequence,
            type=event.type.value,
            created_at=_naive(event.timestamp) or utc_now(),
            stream=event.stream,
            error_category=(
                safe_category(event.error_category)
                if event.type is EventType.ERROR
                else None
            ),
            final_status=(
                event.final_status.value if event.final_status is not None else None
            ),
            trace=trace,
        )

    def _write_trace(self, run_id: str, records: list[TraceRecord]) -> None:
        with db_session.SessionLocal() as db, db.begin():
            append_trace_events(db, records)

    async def _flush_trace(self, turn: ActiveTurn) -> None:
        if not turn.trace_buffer or turn.run_id is None:
            return
        records = list(turn.trace_buffer)
        turn.trace_buffer.clear()
        try:
            await asyncio.to_thread(self._write_trace, turn.run_id, records)
        except Exception as exc:  # noqa: BLE001 - tracing is best-effort
            logger.warning(
                "chat trace events not saved",
                extra={
                    "run_id": turn.run_id,
                    "error_type": type(exc).__name__,
                    "error_category": "save_failed",
                },
            )

    async def _queue_trace(self, turn: ActiveTurn, event: RunEvent) -> None:
        if turn.run_id is None:
            return
        turn.trace_buffer.append(self._trace_record(turn.run_id, event))
        if len(turn.trace_buffer) >= 16 or event.type in {
            EventType.TRACE,
            EventType.ERROR,
            EventType.FINISHED,
        }:
            await self._flush_trace(turn)

    async def _on_event(
        self, turn: ActiveTurn, event: RunEvent, collector: _Collector
    ) -> None:
        await self._queue_trace(turn, event)
        base = self._base(turn)
        channel = turn.channel
        if event.type is EventType.STARTED:
            try:
                await asyncio.to_thread(
                    self._mark_running,
                    turn.run_id,
                    _naive(event.timestamp),
                    turn.handle.resource_id if turn.handle is not None else None,
                )
            except Exception as exc:  # noqa: BLE001
                # The final save writes the state again. Should the service die
                # before that, `submitted_at` already keeps the chat blocked.
                logger.warning(
                    "chat running state not saved",
                    extra={"run_id": turn.run_id, "error_type": type(exc).__name__},
                )
            channel.publish("started", {}, base)
        elif event.type is EventType.OUTPUT:
            # Standard error is diagnostics, never part of the reply.
            if event.stream == "stderr":
                return
            delta, reached = collector.append(event.text or "")
            if reached:
                # The last piece that still fits, together with the truncation mark.
                channel.publish("output", {"text": delta or "", "truncated": True}, base)
            elif delta is not None:
                channel.publish("output", {"text": delta, "truncated": False}, base)
        elif event.type is EventType.USAGE:
            if event.usage is not None:
                collector.usage_reports.append(event.usage)
        elif event.type is EventType.ERROR:
            category = safe_category(event.error_category)
            if category == "display_truncated":
                # The Runtime stopped buffering display text; keep reading.
                if not collector.truncated:
                    collector.truncated = True
                    channel.publish("output", {"text": "", "truncated": True}, base)
                return
            collector.error = (category, safe_message(category))
            turn.error_published = True
            channel.publish("error", {"code": category, "message": collector.error[1]}, base)

    # ----- final result ---------------------------------------------------

    def _submit_failure(self, run_id: str, exc: BaseException) -> TurnOutcome:
        category = safe_category(getattr(exc, "category", None))
        if category in {"cli_error", "internal_error"}:
            category = "submit_failed"
        return _failed(run_id, category)

    def _outcome(self, run_id: str, result: RunResult, collector: _Collector) -> TurnOutcome:
        status = result.status.value
        category: str | None = None
        message: str | None = None
        if status == "failed":
            if collector.error is not None:
                category, message = collector.error
            else:
                category = safe_category(result.error_category)
                message = safe_message(category)
        elif status == "timed_out":
            category, message = "timeout", safe_message("timeout")

        # A reliable complete reply replaces the streamed pieces; it is never appended.
        if status == "succeeded" and result.text:
            text, truncated = _clip(result.text, self.cfg.max_reply_bytes)
        else:
            # No reliable complete result: keep what was received, with its truncation mark.
            text, truncated = collector.text, collector.truncated
        block_code = (
            "cleanup_unconfirmed"
            if (status == "failed" and not result.cleanup_confirmed)
            else None
        )
        return TurnOutcome(
            run_id=run_id,
            status=status,
            text=text,
            truncated=truncated,
            error_category=category,
            error_message=message,
            session_ref=result.session_ref,
            runtime_run_id=result.run_id,
            started_at=_naive(result.started_at),
            ended_at=_naive(result.ended_at) or utc_now(),
            usage=aggregate_usage(collector.usage_reports, result.usage),
            resource_ref=result.resource_id,
            block_code=block_code,
        )

    async def _complete(
        self, turn: ActiveTurn, handle: RunHandle | None, outcome: TurnOutcome
    ) -> None:
        # Whatever happens below, the display stream must be closed.
        await self._flush_trace(turn)
        await self._release_mcp(turn)
        try:
            if handle is not None:
                self._release(handle)
            saved = await self._persist(outcome)
        except Exception as exc:  # noqa: BLE001 - still end the stream; state is in memory
            logger.error(
                "chat completion failed",
                extra={"run_id": turn.run_id, "error_type": type(exc).__name__},
            )
            self._mark_save_failed(turn)
            saved = False
        await self._finalize_admission(turn, outcome)
        base = self._base(turn)
        if saved and outcome.error_category and not turn.error_published:
            # A failed turn always delivers an error before it ends.
            turn.channel.publish(
                "error",
                {"code": outcome.error_category, "message": outcome.error_message},
                base,
            )
        if outcome.usage.reported and saved:
            turn.channel.publish("usage", outcome.usage.payload(), base)
        if not saved:
            self._mark_save_failed(turn)
            turn.channel.publish(
                "error", {"code": "save_failed", "message": safe_message("save_failed")}, base
            )
        else:
            self._finish(turn)
        turn.channel.publish(
            "finished",
            {"status": outcome.status, "saved": saved, "truncated": outcome.truncated},
            base,
        )
        turn.channel.finish()

    def _release(self, handle: RunHandle) -> None:
        try:
            handle.release()
        except runtime_errors.RuntimeError:
            # The Runtime's own error base (not the builtin): cleanup is
            # unconfirmed, so the manager keeps the handle for its checks.
            pass

    async def _persist(self, outcome: TurnOutcome) -> bool:
        """Write the final result, retrying only the database write."""
        return await self._retry(outcome.run_id, "final", lambda: self._save(outcome))

    async def _finalize_admission(self, turn: ActiveTurn, outcome: TurnOutcome) -> None:
        """Settle or release a reservation once the Run reached a terminal state."""
        if turn.admission is None or turn.admission.reservation is None:
            return
        try:
            await asyncio.to_thread(
                self.admission.finalize_decision,
                turn.admission,
                turn.admission_principal,
                outcome.usage,
                status=outcome.status,
                error_code=outcome.error_category,
                request_id=turn.run_id,
            )
        except AdmissionBlocked as exc:
            logger.warning(
                "chat admission finalization failed",
                extra={
                    "run_id": turn.run_id,
                    "error_code": exc.code,
                    "error_category": "admission_blocked",
                },
            )
        except Exception as exc:  # noqa: BLE001 - never lose the run's final state
            logger.warning(
                "chat admission finalization failed",
                extra={"run_id": turn.run_id, "error_type": type(exc).__name__},
            )

    async def _retry(self, run_id: str, write: str, action: Callable[[], None]) -> bool:
        """Run one database write, retrying a few times. Whatever produced its
        data is never redone."""
        for attempt in range(1, self.cfg.save_max_attempts + 1):
            try:
                await asyncio.to_thread(action)
                return True
            except Exception as exc:  # noqa: BLE001 - retried; the CLI is never re-run
                logger.error(
                    "chat write failed",
                    extra={
                        "run_id": run_id,
                        "write": write,
                        "error_type": type(exc).__name__,
                        "error_category": "save_failed",
                    },
                )
                if attempt < self.cfg.save_max_attempts:
                    await asyncio.sleep(0.25 * attempt)
        return False

    # ----- stop -----------------------------------------------------------

    async def stop(self, session_id: str) -> dict[str, Any]:
        """Register a stop request and forward it once to the current handle."""
        await self._verify_session_owner(session_id)
        send_now = False
        turn = await self._active_turn(session_id)
        if turn is not None:
            async with self._lock:
                if self._turns.get(session_id) is turn and not turn.done:
                    turn.cancel_requested = True
                    if turn.handle is not None and not turn.cancel_sent:
                        turn.cancel_sent = True
                        send_now = True
                else:
                    turn = None
        if turn is None:
            session = await asyncio.to_thread(self._session_status, session_id)
            return {
                "session_id": session["session_id"],
                "run_id": None,
                "accepted": False,
                "status": session["status"],
            }
        if turn.mcp_token is not None:
            # A cancelled run can no longer use its MCP credential.
            await asyncio.to_thread(self._revoke_token, turn.mcp_token)
        if send_now and turn.handle is not None:
            await turn.handle.cancel()
        return {
            "session_id": turn.session_id,
            "run_id": turn.run_id,
            "accepted": True,
            "status": "stopping",
        }

    async def _active_turn(self, session_id: str) -> ActiveTurn | None:
        turn = self._turns.get(session_id)
        if turn is None or turn.done:
            return None
        if turn.run_id is None:
            # The send is still being recorded; wait for its run id.
            await turn.ready.wait()
        return turn if turn.run_id is not None and not turn.done else None

    async def _publish_handle(self, turn: ActiveTurn, handle: RunHandle) -> None:
        """Publish the handle and honour a stop that arrived before it existed."""
        async with self._lock:
            turn.handle = handle
            must_cancel = turn.cancel_requested and not turn.cancel_sent
            if must_cancel:
                turn.cancel_sent = True
        if must_cancel:
            await handle.cancel()

    # ----- coordinator bookkeeping ---------------------------------------

    def _status_override(self, session_id: str) -> str | None:
        return "save_failed" if session_id in self._save_failed else None

    async def _open(self, session_id: str) -> ActiveTurn:
        async with self._lock:
            if session_id in self._turns:
                raise session_busy("running", None)
            turn = ActiveTurn(session_id, self._max_events, self._max_bytes)
            self._turns[session_id] = turn
            return turn

    def _resolve(self, turn: ActiveTurn, record: TurnRecord | None) -> None:
        turn.record = record
        turn.run_id = record.run_id if record is not None else None
        turn.ready.set()
        if record is None:
            current = self._turns.get(turn.session_id)
            if current is turn:
                self._turns.pop(turn.session_id, None)

    def _finish(self, turn: ActiveTurn) -> None:
        turn.done = True
        current = self._turns.get(turn.session_id)
        if current is turn:
            self._turns.pop(turn.session_id, None)
        self._save_failed.pop(turn.session_id, None)

    def _mark_save_failed(self, turn: ActiveTurn) -> None:
        turn.done = True
        current = self._turns.get(turn.session_id)
        if current is turn:
            self._turns.pop(turn.session_id, None)
        self._save_failed[turn.session_id] = turn.run_id or ""

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "chat background task failed",
                extra={"error_type": type(error).__name__, "error_category": "internal_error"},
            )

    def _base(self, turn: ActiveTurn) -> dict[str, Any]:
        return {
            "session_id": turn.session_id,
            "run_id": turn.run_id,
            "request_id": turn.record.request_id if turn.record is not None else None,
        }


__all__ = ["ActiveTurn", "ChatService", "chat_config_from"]
