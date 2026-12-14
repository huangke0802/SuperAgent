from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api.routes import (
    admin,
    agents,
    auth,
    automations,
    chat,
    connectors,
    cost,
    directory,
    drafts,
    health,
    inbox,
    integrations,
    models,
    projects,
    skills,
    tasks,
)
from .admission.service import AdmissionService
from .automation.config import automation_config_from
from .automation.errors import AutomationError
from .automation.service import AutomationService
from .auth.errors import AuthError
from .auth.security import CSRF_HEADER, CSRF_HEADER_VALUE, SESSION_COOKIE_NAME
from .auth.service import bootstrap_legacy_identity
from .chat.errors import ChatError
from .chat.service import ChatService, chat_config_from
from .collaboration.common import CollabError
from .cost.service import CostService
from .connectors.errors import ConnectorError
from .core.config import settings
from .core.logging import configure_logging
from .core.responses import failure, request_id_for
from .inbox.config import inbox_config_from
from .inbox.errors import InboxError
from .inbox.service import InboxService
from .mcp.config import mcp_config_from
from .mcp.errors import DraftError
from .mcp.server import build_mcp_app
from .mcp.service import McpService
from .models.errors import ModelError
from .runtime.config import runtime_config_from_settings
from .runtime.registry import build_manager
from .tasks.config import task_config_from
from .tasks.errors import TaskError
from .tasks.service import TaskService

configure_logging()
logger = logging.getLogger("superagent.api")


class _TaskServiceProxy:
    """The MCP app is mounted at build time; TaskService exists after lifespan starts."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    def __getattr__(self, name: str) -> Any:
        return getattr(self._app.state.tasks, name)


@asynccontextmanager
async def chat_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Build the Runtime once per process and own the chat background turns."""
    runtime = build_manager(runtime_config_from_settings(settings))
    # One admission gate for Chat and Inbox: routing and Token reservation are
    # decided before a CLI starts, never after.
    cost_service = CostService(timezone_name=settings.cost_timezone)
    admission = AdmissionService(cost_service)
    app.state.cost = cost_service
    service = ChatService(
        chat_config_from(settings, runtime.config),
        runtime,
        sse_queue_events=settings.chat_sse_queue_events,
        sse_queue_bytes=settings.chat_sse_queue_bytes,
        heartbeat_seconds=settings.chat_heartbeat_seconds,
        admission=admission,
    )
    app.state.chat = service
    task_cfg = task_config_from(settings, runtime.config)
    task_service = TaskService(
        task_cfg,
        runtime,
        scan_seconds=settings.task_schedule_interval_seconds,
        watchdog_enabled=settings.task_watchdog_enabled,
        watchdog_interval_seconds=settings.task_watchdog_interval_seconds,
    )
    app.state.tasks = task_service
    inbox_service = InboxService(
        inbox_config_from(settings, runtime.config), runtime, task_service, admission=admission
    )
    inbox_service.recover(inbox_service.cfg.default_identity_id, inbox_service.cfg.default_owner_user_id)
    app.state.inbox = inbox_service
    automation_service = AutomationService(
        automation_config_from(settings, task_cfg),
        task_service,
        scan_seconds=settings.automation_scan_interval_seconds,
    )
    app.state.automations = automation_service
    # The mounted MCP sub-app has its own lifespan; Starlette does not run it
    # for mounts, so the host must enter it here or every MCP request fails.
    exit_stack = AsyncExitStack()
    mcp_server = getattr(app.state, "mcp_server", None)
    if mcp_server is not None:
        await exit_stack.enter_async_context(mcp_server.session_manager.run())
    recovered = await service.start()
    if recovered:
        logger.info(
            "chat startup recovery finished",
            extra={"event_type": "chat_recovery", "error_category": "service_interrupted"},
        )
    interrupted = await task_service.start()
    if interrupted:
        logger.info(
            "task startup recovery finished",
            extra={"event_type": "task_recovery", "error_category": "service_interrupted"},
        )
    await automation_service.start()
    await inbox_service.start()
    try:
        yield
    finally:
        # In-flight work is left in the database; the Runtime then stops and cleans every run.
        await inbox_service.shutdown()
        await automation_service.shutdown()
        await task_service.shutdown()
        await service.shutdown()
        closed = await service.runtime.close()
        unconfirmed = list(closed.get("unconfirmed_resources") or [])
        logger.info(
            "runtime closed",
            extra={
                "event_type": "runtime_close",
                "stopped_runs": closed.get("stopped_runs"),
                "unconfirmed_resources": len(unconfirmed),
            },
        )
        if unconfirmed:
            # Not a promise that everything stopped: what to check is recorded here.
            logger.error(
                "runtime resources unconfirmed after close",
                extra={"event_type": "runtime_close_unconfirmed", "resource_refs": unconfirmed},
            )
        await exit_stack.aclose()


def application_lifespan(*, chat_enabled: bool):
    """Auth bootstrap always runs; chat services only when chat is enabled."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.auth_enabled:
            await run_in_threadpool(bootstrap_legacy_identity)
        if chat_enabled:
            async with chat_lifespan(app):
                yield
        else:
            yield

    return lifespan


def create_app(*, chat_enabled: bool = True) -> FastAPI:
    app = FastAPI(title="SuperAgent API", version="0.1.0")
    app.include_router(health.router, prefix="/api/v1")
    # Auth is part of the API contract even with chat services switched off.
    app.include_router(auth.router, prefix="/api/v1")
    # Model configuration only needs the database and the identity context.
    app.include_router(models.router, prefix="/api/v1")
    app.include_router(skills.router, prefix="/api/v1")
    # Connectors only need the database and the identity context.
    app.include_router(connectors.router, prefix="/api/v1")
    # Company-wide integration settings; the matching connector rows are read-only.
    app.include_router(integrations.router, prefix="/api/v1")
    # Cost governance only needs the database and the identity context; its
    # router carries the full prefix and creates the service lazily.
    app.include_router(cost.router)
    # Section 14 collaboration only needs auth and the database.
    app.include_router(admin.router, prefix="/api/v1")
    app.include_router(directory.router, prefix="/api/v1")
    app.include_router(agents.router, prefix="/api/v1")
    app.include_router(projects.router, prefix="/api/v1")
    app.router.lifespan_context = application_lifespan(chat_enabled=chat_enabled)
    if chat_enabled:
        app.include_router(chat.router, prefix="/api/v1")
        app.include_router(drafts.router, prefix="/api/v1")
        app.include_router(tasks.router, prefix="/api/v1")
        app.include_router(inbox.router, prefix="/api/v1")
        app.include_router(automations.router, prefix="/api/v1")
        mcp_cfg = mcp_config_from(settings)
        mcp_service = McpService(mcp_cfg, _TaskServiceProxy(app))
        mcp_server, mcp_app = build_mcp_app(mcp_service, mcp_cfg)
        app.state.mcp = mcp_service
        app.state.mcp_server = mcp_server
        app.mount("/mcp", mcp_app)

    @app.exception_handler(AuthError)
    async def auth_error_handler(request: Request, exc: AuthError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(ChatError)
    async def chat_error_handler(request: Request, exc: ChatError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(TaskError)
    async def task_error_handler(request: Request, exc: TaskError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(AutomationError)
    async def automation_error_handler(request: Request, exc: AutomationError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(InboxError)
    async def inbox_error_handler(request: Request, exc: InboxError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(DraftError)
    async def draft_error_handler(request: Request, exc: DraftError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(ModelError)
    async def model_error_handler(request: Request, exc: ModelError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(ConnectorError)
    async def connector_error_handler(request: Request, exc: ConnectorError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.exception_handler(CollabError)
    async def collaboration_error_handler(request: Request, exc: CollabError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex
        if (
            settings.auth_enabled
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.cookies.get(SESSION_COOKIE_NAME)
            and request.headers.get(CSRF_HEADER) != CSRF_HEADER_VALUE
        ):
            response = failure(
                request, 403, "CSRF_REJECTED", "请求缺少必要的安全校验头"
            )
            response.headers["X-Request-ID"] = request.state.request_id
            return response
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except AuthError as exc:
            # Do not let the outer middleware turn a known auth failure into 500.
            response = failure(request, exc.status_code, exc.code, exc.message, exc.data)
        except ModelError as exc:
            response = failure(request, exc.status_code, exc.code, exc.message, exc.data)
        except Exception as exc:
            logger.error(
                "unhandled exception",
                extra={
                    "error_type": type(exc).__name__,
                    "request_id": request.state.request_id,
                },
            )
            response = failure(
                request, 500, "INTERNAL_ERROR", "服务器内部错误"
            )
        duration_ms = int((time.perf_counter() - started) * 1000)
        response.headers["X-Request-ID"] = request.state.request_id
        logger.info(
            "http request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
                "request_id": request.state.request_id,
            },
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ):
        errors = [
            {"loc": list(error.get("loc", [])), "type": error.get("type")}
            for error in exc.errors()
        ]
        return failure(
            request,
            422,
            "VALIDATION_ERROR",
            "请求参数校验失败",
            {"errors": errors},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return failure(request, 404, "NOT_FOUND", "请求路径不存在")
        if exc.status_code == 405:
            return failure(request, 405, "METHOD_NOT_ALLOWED", "请求方法不支持")
        return failure(request, exc.status_code, "HTTP_ERROR", "请求无法处理")

    @app.exception_handler(Exception)
    async def internal_error_handler(request: Request, exc: Exception):
        logger.error(
            "unhandled exception",
            extra={
                "error_type": type(exc).__name__,
                "request_id": request_id_for(request),
            },
        )
        return failure(request, 500, "INTERNAL_ERROR", "服务器内部错误")

    return app


app = create_app()
