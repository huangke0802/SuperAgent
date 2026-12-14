from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...core.config import settings
from ...core.responses import success
from ...inbox.errors import InboxError, invalid
from ...inbox.service import InboxService

router = APIRouter(tags=["inbox"], dependencies=[Depends(require_identity)])

PAGE_DEFAULT = 50
PAGE_MAX = 100


def service_for(request: Request) -> InboxService:
    service: InboxService | None = getattr(request.app.state, "inbox", None)
    if service is None:
        raise InboxError(503, "SERVICE_UNAVAILABLE", "Inbox 服务尚未就绪")
    return service


def scope(request: Request) -> tuple[str, str]:
    """Identity and employee owner come only from the verified session."""
    identity_id = request.state.identity_id
    auth_data = getattr(request.state, "auth_data", None)
    owner_user_id = (
        str(auth_data.get("user_id") or identity_id)
        if isinstance(auth_data, dict)
        else settings.chat_identity_id
    )
    return identity_id, owner_user_id


@router.post("/inbox/mock-events", status_code=201)
async def mock_event(request: Request, payload: Annotated[Any, Body()] = None) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).inject_mock_event, identity_id, owner_user_id, payload
    )
    return success(request, data)


@router.get("/inbox/events")
async def events(
    request: Request,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).events, identity_id, owner_user_id, cursor, limit
    )
    return success(request, data)


@router.get("/inbox/batches/{batch_id}")
async def batch(request: Request, batch_id: str) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).batch, identity_id, owner_user_id, batch_id
    )
    return success(request, data)


@router.get("/inbox/proposals")
async def proposals(
    request: Request,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).proposals, identity_id, owner_user_id, cursor, limit
    )
    return success(request, data)


@router.get("/inbox/proposals/{proposal_id}")
async def proposal(request: Request, proposal_id: str) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).proposal, identity_id, owner_user_id, proposal_id
    )
    return success(request, data)


@router.post("/inbox/proposals/{proposal_id}/confirm")
async def confirm_proposal(
    request: Request, proposal_id: str, _: Annotated[Any, Body()] = None
) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).confirm, identity_id, owner_user_id, proposal_id
    )
    return success(request, data)


@router.post("/inbox/proposals/{proposal_id}/cancel")
async def cancel_proposal(
    request: Request, proposal_id: str, _: Annotated[Any, Body()] = None
) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).cancel, identity_id, owner_user_id, proposal_id
    )
    return success(request, data)


@router.post("/inbox/batches/{batch_id}/retry")
async def retry_batch(
    request: Request, batch_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    if payload is not None and not isinstance(payload, dict):
        raise invalid("请求体必须是对象")
    confirmed = bool(payload.get("confirm_stopped", False)) if payload else False
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).retry,
        identity_id,
        owner_user_id,
        batch_id,
        confirmed=confirmed,
    )
    return success(request, data)


@router.get("/inbox/work-items")
async def work_items(
    request: Request,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).work_items, identity_id, owner_user_id, cursor, limit
    )
    return success(request, data)


@router.post("/inbox/todos/{work_item_id}/resolve")
async def resolve_todo(
    request: Request, work_item_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).resolve_todo,
        identity_id,
        owner_user_id,
        work_item_id,
        payload,
    )
    return success(request, data)


@router.get("/inbox/tasks/{task_id}/advancements")
async def advancements(
    request: Request,
    task_id: str,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
) -> Any:
    identity_id, owner_user_id = scope(request)
    data = await run_in_threadpool(
        service_for(request).advancements, identity_id, owner_user_id, task_id, cursor, limit
    )
    return success(request, data)
