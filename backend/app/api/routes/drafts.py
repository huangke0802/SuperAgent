from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...chat.errors import ChatError
from ...chat.service import ChatService
from ...core.responses import request_id_for, success

router = APIRouter(
    prefix="/chat", tags=["task-drafts"], dependencies=[Depends(require_identity)]
)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-store",
    "X-Accel-Buffering": "no",
}


def service_for(request: Request) -> ChatService:
    service: ChatService | None = getattr(request.app.state, "chat", None)
    if service is None:
        raise ChatError(503, "SERVICE_UNAVAILABLE", "聊天服务尚未就绪")
    return service


def mcp_service_for(request: Request) -> Any:
    service = getattr(request.app.state, "mcp", None)
    if service is None:
        raise ChatError(503, "SERVICE_UNAVAILABLE", "MCP 服务尚未就绪")
    return service


async def _sse(channel, heartbeat_seconds: float) -> AsyncIterator[bytes]:
    async for frame in channel.stream(heartbeat_seconds):
        yield frame.encode("utf-8")


@router.get("/sessions/{session_id}/task-drafts")
async def list_drafts(request: Request, session_id: str) -> Any:
    service = service_for(request)
    await service.verify_session_owner(session_id)
    data = await run_in_threadpool(
        mcp_service_for(request).drafts, request.state.identity_id, session_id
    )
    return success(request, data)


@router.post("/sessions/{session_id}/task-drafts/{draft_id}/confirm")
async def confirm_draft(
    request: Request,
    session_id: str,
    draft_id: str,
    _: dict[str, Any] | None = Body(default=None),
) -> Any:
    service = service_for(request)
    await service.verify_session_owner(session_id)
    data = await run_in_threadpool(
        mcp_service_for(request).confirm,
        request.state.identity_id,
        session_id,
        draft_id,
    )
    return success(request, data)


@router.post("/sessions/{session_id}/task-drafts/{draft_id}/cancel")
async def cancel_draft(
    request: Request,
    session_id: str,
    draft_id: str,
    _: dict[str, Any] | None = Body(default=None),
) -> Any:
    service = service_for(request)
    await service.verify_session_owner(session_id)
    data = await run_in_threadpool(
        mcp_service_for(request).cancel,
        request.state.identity_id,
        session_id,
        draft_id,
    )
    return success(request, data)


@router.post("/sessions/{session_id}/task-drafts/{draft_id}/continue")
async def continue_draft(
    request: Request,
    session_id: str,
    draft_id: str,
    _: dict[str, Any] | None = Body(default=None),
) -> Any:
    """All preconditions are checked as JSON before an SSE stream is opened."""
    service = service_for(request)
    turn = await service.continue_from_draft(
        session_id, draft_id, request_id_for(request)
    )
    await service.start_turn_safely(turn)
    return StreamingResponse(
        _sse(turn.channel, service.heartbeat_seconds),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
