from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...collaboration import admin as admin_service
from ...core.responses import success

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_identity)])


@router.get("/users")
async def list_users(request: Request) -> Any:
    return success(request, await run_in_threadpool(admin_service.list_users, request))


@router.post("/users")
async def create_user(request: Request, payload: Annotated[Any, Body()] = None) -> Any:
    return success(request, await run_in_threadpool(admin_service.create_user, request, payload))


@router.patch("/users/{user_id}")
async def patch_user(
    request: Request, user_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(admin_service.patch_user, request, user_id, payload),
    )
