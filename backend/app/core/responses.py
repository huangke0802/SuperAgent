from __future__ import annotations

import uuid
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


def request_id_for(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    if not request_id:
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id
    return request_id


def success(request: Request, data: dict[str, Any] | None = None) -> JSONResponse:
    return JSONResponse(
        content={
            "code": "OK",
            "message": "success",
            "data": data or {},
            "request_id": request_id_for(request),
        }
    )


def failure(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    data: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "code": code,
            "message": message,
            "data": data or {},
            "request_id": request_id_for(request),
        },
    )
