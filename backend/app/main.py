from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api.routes import chat, health
from .chat.errors import ChatError
from .chat.service import ChatService, chat_config_from
from .core.config import settings
from .core.logging import configure_logging
from .core.responses import failure, request_id_for
from .runtime.config import runtime_config_from_settings
from .runtime.registry import build_manager

configure_logging()
logger = logging.getLogger("superagent.api")


@asynccontextmanager
async def chat_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Build the Runtime once per process and own the chat background turns."""
    runtime = build_manager(runtime_config_from_settings(settings))
    service = ChatService(
        chat_config_from(settings, runtime.config),
        runtime,
        sse_queue_events=settings.chat_sse_queue_events,
        sse_queue_bytes=settings.chat_sse_queue_bytes,
        heartbeat_seconds=settings.chat_heartbeat_seconds,
    )
    app.state.chat = service
    recovered = await service.start()
    if recovered:
        logger.info(
            "chat startup recovery finished",
            extra={"event_type": "chat_recovery", "error_category": "service_interrupted"},
        )
    try:
        yield
    finally:
        # Stops the display tasks; the Runtime then stops and cleans every run.
        await service.shutdown()
        await service.runtime.close()
        logger.info("runtime closed", extra={"event_type": "runtime_close"})


def create_app(*, chat_enabled: bool = True) -> FastAPI:
    app = FastAPI(title="SuperAgent API", version="0.1.0")
    app.include_router(health.router, prefix="/api/v1")
    if chat_enabled:
        app.include_router(chat.router, prefix="/api/v1")
        app.router.lifespan_context = chat_lifespan

    @app.exception_handler(ChatError)
    async def chat_error_handler(request: Request, exc: ChatError) -> Any:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex
        started = time.perf_counter()
        try:
            response = await call_next(request)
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
