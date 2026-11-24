from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api.routes import health
from .core.logging import configure_logging
from .core.responses import failure, request_id_for

configure_logging()
logger = logging.getLogger("superagent.api")


def create_app() -> FastAPI:
    app = FastAPI(title="SuperAgent API", version="0.1.0")
    app.include_router(health.router, prefix="/api/v1")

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
