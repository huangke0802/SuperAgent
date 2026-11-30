from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...chat.errors import ChatError
from ...chat.service import ChatService
from ...core.responses import request_id_for, success

router = APIRouter(
    prefix="/chat", tags=["chat"], dependencies=[Depends(require_identity)]
)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-store",
    # Tells Nginx not to buffer this response.
    "X-Accel-Buffering": "no",
}


def service_for(request: Request) -> ChatService:
    service: ChatService | None = getattr(request.app.state, "chat", None)
    if service is None:
        raise ChatError(503, "SERVICE_UNAVAILABLE", "聊天服务尚未就绪")
    return service


async def _sse(channel, heartbeat_seconds: float) -> AsyncIterator[bytes]:
    async for frame in channel.stream(heartbeat_seconds):
        yield frame.encode("utf-8")


def _validate_content(service: ChatService, content: object) -> str:
    limit = service.cfg.max_message_bytes
    if not isinstance(content, str):
        raise ChatError(
            422,
            "VALIDATION_ERROR",
            "消息格式不正确",
            {"errors": [{"loc": ["content"], "type": "string"}]},
        )
    if not content.strip():
        raise ChatError(
            422,
            "VALIDATION_ERROR",
            "消息不能为空白",
            {"errors": [{"loc": ["content"], "type": "blank"}]},
        )
    size = len(content.encode("utf-8"))
    if size > limit:
        raise ChatError(
            422,
            "VALIDATION_ERROR",
            f"消息超过 {limit} 字节上限",
            {"errors": [{"loc": ["content"], "type": "too_long", "limit": limit}]},
        )
    return content


@router.post("/sessions")
async def create_session(request: Request) -> Any:
    service = service_for(request)
    data = await run_in_threadpool(service.create_session)
    response = success(request, data)
    response.status_code = 201
    return response


@router.get("/sessions")
async def list_sessions(request: Request, include_archived: bool = False) -> Any:
    service = service_for(request)
    data = {
        "sessions": await run_in_threadpool(service.list_sessions, include_archived)
    }
    return success(request, data)


@router.patch("/sessions/{session_id}")
async def rename_session(
    request: Request,
    session_id: str,
    payload: Annotated[dict[str, Any], Body()],
) -> Any:
    service = service_for(request)
    data = await run_in_threadpool(service.rename, session_id, (payload or {}).get("title"))
    return success(request, data)


@router.post("/sessions/{session_id}/archive")
async def archive_session(
    request: Request,
    session_id: str,
    payload: Annotated[dict[str, Any], Body()],
) -> Any:
    archived = (payload or {}).get("archived")
    if not isinstance(archived, bool):
        raise ChatError(
            422,
            "VALIDATION_ERROR",
            "归档参数不正确",
            {"errors": [{"loc": ["archived"], "type": "boolean"}]},
        )
    service = service_for(request)
    data = await run_in_threadpool(service.archive, session_id, archived)
    return success(request, data)


@router.delete("/sessions/{session_id}")
async def delete_session(request: Request, session_id: str) -> Any:
    service = service_for(request)
    data = await run_in_threadpool(service.delete, session_id)
    return success(request, data)


@router.get("/sessions/{session_id}/messages")
async def list_messages(request: Request, session_id: str) -> Any:
    service = service_for(request)
    data = await run_in_threadpool(service.messages, session_id)
    return success(request, data)


@router.get("/sessions/{session_id}/runs/{run_id}/trace")
async def read_run_trace(request: Request, session_id: str, run_id: str) -> Any:
    service = service_for(request)
    data = await run_in_threadpool(service.trace, session_id, run_id)
    return success(request, data)


@router.post("/sessions/{session_id}/messages")
async def send_message(
    request: Request,
    session_id: str,
    payload: Annotated[dict[str, Any], Body()],
) -> Any:
    """Validate and save first; then answer with `text/event-stream`."""
    service = service_for(request)
    content = _validate_content(service, (payload or {}).get("content"))
    request_id = request_id_for(request)

    # Validation failures and a failed first save are plain JSON errors; no CLI starts.
    turn = await service.send(session_id, content, request_id)
    await service.start_turn_safely(turn)
    return StreamingResponse(
        _sse(turn.channel, service.heartbeat_seconds),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/sessions/{session_id}/stop")
async def stop_session(
    request: Request,
    session_id: str,
    _: dict[str, Any] | None = Body(default=None),
) -> Any:
    service = service_for(request)
    data = await service.stop(session_id)
    return success(request, data)
