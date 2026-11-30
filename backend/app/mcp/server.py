"""Official MCP SDK server: per-request grants, filtered tools and safe audit."""

from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from starlette.concurrency import run_in_threadpool

from ..db import session as db_session
from ..tasks.errors import TaskError
from .config import CONFIRM_TOOLS, DISCUSSION_TOOLS, McpConfig
from .errors import DraftError, GrantError
from .service import McpService
from .storage import GrantContext, add_audit, resolve_grant

logger = logging.getLogger("superagent.mcp")

UNAUTHORIZED = -32001
TOOL_NOT_ALLOWED = -32003
INVALID_ARGUMENTS = -32602

_current_grant: ContextVar[GrantContext | None] = ContextVar("mcp_grant", default=None)
_audit_category: ContextVar[str | None] = ContextVar("mcp_audit_category", default=None)
_audit_draft_id: ContextVar[str | None] = ContextVar("mcp_audit_draft_id", default=None)
_audit_task_id: ContextVar[str | None] = ContextVar("mcp_audit_task_id", default=None)


def _bearer(headers: Any) -> str | None:
    # The browser session cookie is deliberately ignored here.
    value = headers.get("authorization") if headers is not None else None
    if not value or not isinstance(value, str):
        return None
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _category_for(exc: BaseException) -> str:
    if isinstance(exc, GrantError):
        return exc.code
    if isinstance(exc, DraftError):
        return exc.code
    if isinstance(exc, TaskError):
        return exc.code.lower()
    if isinstance(exc, MCPError):
        if exc.code in {UNAUTHORIZED, TOOL_NOT_ALLOWED}:
            return "tool_not_allowed"
        return "invalid_arguments" if exc.code == INVALID_ARGUMENTS else "internal_error"
    return "internal_error"


class _GrantMiddleware:
    """Resolve the Bearer grant before any MCP handler, on every request."""

    async def __call__(self, ctx, call_next):  # noqa: ANN001, ANN002
        request = getattr(ctx, "request", None)
        token = _bearer(getattr(request, "headers", None))
        grant = await run_in_threadpool(_resolve, token) if token else None
        if grant is None:
            raise MCPError(UNAUTHORIZED, "MCP credential missing or invalid")

        grant_token = _current_grant.set(grant)
        category_token = _audit_category.set(None)
        draft_token = _audit_draft_id.set(None)
        task_token = _audit_task_id.set(None)
        tool_name = ""
        try:
            params = ctx.params or {}
            if isinstance(params, dict):
                raw_name = params.get("name")
                tool_name = raw_name if isinstance(raw_name, str) else ""
            result = await call_next(ctx)
            if _audit_category.get() is None and getattr(result, "is_error", False):
                _audit_category.set("tool_error")
            return result
        except BaseException as exc:  # noqa: BLE001 - audit and re-raise unchanged
            category = _audit_category.get()
            if category is None:
                category = "cancelled" if isinstance(exc, Exception) is False else _category_for(exc)
            _audit_category.set(category)
            raise
        finally:
            if ctx.method == "tools/call" and tool_name:
                await run_in_threadpool(
                    _write_audit,
                    grant,
                    tool_name,
                    _audit_category.get() or "ok",
                    _audit_draft_id.get(),
                    _audit_task_id.get(),
                )
            _current_grant.reset(grant_token)
            _audit_category.reset(category_token)
            _audit_draft_id.reset(draft_token)
            _audit_task_id.reset(task_token)


def _resolve(token: str) -> GrantContext | None:
    with db_session.SessionLocal() as db:
        return resolve_grant(db, token)


def _write_audit(
    grant: GrantContext,
    tool_name: str,
    category: str,
    draft_id: str | None,
    task_id: str | None,
) -> None:
    try:
        with db_session.SessionLocal() as db, db.begin():
            add_audit(
                db,
                identity_id=grant.identity_id,
                tool_name=tool_name,
                result_category=category,
                chat_run_id=grant.chat_run_id,
                draft_id=draft_id,
                task_id=task_id,
            )
    except Exception:  # noqa: BLE001 - audit must never break a tool response
        logger.warning("mcp audit write failed", extra={"error_category": "save_failed"})


def _reject_scope_args(ctx: Context, allowed: set[str]) -> None:
    """Identity, session, workspace and credentials are never tool arguments."""
    params = getattr(ctx.request_context, "params", None) or {}
    arguments = params.get("arguments", {}) if hasattr(params, "get") else {}
    extra = set(arguments) - allowed
    if extra:
        _audit_category.set("invalid_arguments")
        raise ToolError("invalid_arguments")


def _require_tool(ctx: Context, name: str) -> GrantContext:
    grant = _current_grant.get()
    if grant is None:  # pragma: no cover - middleware always sets it first
        raise MCPError(UNAUTHORIZED, "MCP credential missing or invalid")
    if name not in grant.allowed_tools:
        _audit_category.set("tool_not_allowed")
        raise ToolError("tool_not_allowed")
    return grant


def _tool(grant: GrantContext, name: str, payload: dict[str, Any]) -> str:
    """Read the audit ids from the tool's safe response, never from arguments."""
    draft_id = payload.get("draft_id")
    task_id = payload.get("task_id")
    if isinstance(draft_id, str) and draft_id.isalnum():
        _audit_draft_id.set(draft_id)
    if isinstance(task_id, str) and task_id.isalnum():
        _audit_task_id.set(task_id)
    _audit_category.set("ok")
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class SuperAgentMCPServer(MCPServer):
    def __init__(self, service: McpService, cfg: McpConfig) -> None:
        super().__init__(name="superagent", middleware=[_GrantMiddleware()])
        self.service = service
        self.cfg = cfg
        self._register_tools()

    async def list_tools(self):  # noqa: ANN201
        """The list is a projection of this request's grant, not a global registry."""
        tools = await super().list_tools()
        grant = _current_grant.get()
        if grant is None:
            return []
        allowed = set(grant.allowed_tools)
        return [tool for tool in tools if tool.name in allowed]

    def _register_tools(self) -> None:
        @self.tool(
            name="prepare_task",
            description="从聊天轮次创建任务草案；不创建 Task，也不启动任何执行。",
        )
        async def prepare_task(
            goal: str,
            title: str | None = "",
            acceptance_criteria: list[str] | None = None,
            input_template_id: str | None = None,
            ctx: Context | None = None,
        ) -> str:
            assert ctx is not None
            grant = _require_tool(ctx, "prepare_task")
            _reject_scope_args(
                ctx, {"title", "goal", "acceptance_criteria", "input_template_id"}
            )
            try:
                result = await run_in_threadpool(
                    self.service.prepare_task,
                    grant,
                    {
                        "title": title,
                        "goal": goal,
                        "acceptance_criteria": acceptance_criteria,
                        "input_template_id": input_template_id,
                    },
                )
            except (DraftError, TaskError) as exc:
                _audit_category.set(exc.code.lower())
                raise ToolError("invalid_arguments") from None
            return _tool(grant, "prepare_task", result)

        @self.tool(
            name="create_task",
            description="使用已确认且未过期的草案原文创建唯一 Task；重复调用返回原 Task。",
        )
        async def create_task(draft_id: str, ctx: Context | None = None) -> str:
            assert ctx is not None
            grant = _require_tool(ctx, "create_task")
            _reject_scope_args(ctx, {"draft_id"})
            if not isinstance(draft_id, str) or not draft_id.strip() or len(draft_id) > 64:
                _audit_category.set("invalid_arguments")
                raise ToolError("invalid_arguments")
            try:
                result = await run_in_threadpool(self.service.create_task, grant, draft_id.strip())
            except DraftError as exc:
                _audit_category.set(exc.code)
                raise ToolError(exc.code) from None
            except TaskError as exc:
                _audit_category.set(exc.code.lower())
                raise ToolError("invalid_arguments") from None
            return _tool(grant, "create_task", result)

        @self.tool(
            name="list_tasks",
            description="列出当前授权身份可见的任务摘要。",
        )
        async def list_tasks(
            page: int = 1,
            limit: int = 20,
            ctx: Context | None = None,
        ) -> str:
            assert ctx is not None
            grant = _require_tool(ctx, "list_tasks")
            _reject_scope_args(ctx, {"page", "limit"})
            if not isinstance(page, int) or not isinstance(limit, int) or page < 1 or not 1 <= limit <= 100:
                _audit_category.set("invalid_arguments")
                raise ToolError("invalid_arguments")
            result = await run_in_threadpool(self.service.list_tasks, grant, page, limit)
            return _tool(grant, "list_tasks", result)

        @self.tool(
            name="get_task",
            description="读取一个当前授权身份可见的任务摘要。",
        )
        async def get_task(task_id: str, ctx: Context | None = None) -> str:
            assert ctx is not None
            grant = _require_tool(ctx, "get_task")
            _reject_scope_args(ctx, {"task_id"})
            if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 64:
                _audit_category.set("invalid_arguments")
                raise ToolError("invalid_arguments")
            try:
                result = await run_in_threadpool(self.service.get_task, grant, task_id.strip())
            except TaskError as exc:
                _audit_category.set(exc.code.lower())
                raise ToolError("task_not_found") from None
            return _tool(grant, "get_task", result)


def build_mcp_app(service: McpService, cfg: McpConfig):  # noqa: ANN201
    """Mountable Starlette app. The host lifespan must run session_manager.run()."""
    server = SuperAgentMCPServer(service, cfg)
    return server, server.streamable_http_app(
        streamable_http_path="/",
        transport_security=cfg.transport_security,
        host="127.0.0.1",
    )


__all__ = [
    "CONFIRM_TOOLS",
    "DISCUSSION_TOOLS",
    "SuperAgentMCPServer",
    "build_mcp_app",
]
