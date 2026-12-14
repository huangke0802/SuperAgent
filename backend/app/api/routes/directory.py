from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...collaboration import admin as admin_service
from ...core.responses import success

router = APIRouter(
    prefix="/directory", tags=["directory"], dependencies=[Depends(require_identity)]
)


@router.get("/users")
async def directory_users(request: Request) -> Any:
    return success(request, await run_in_threadpool(admin_service.directory, request))
