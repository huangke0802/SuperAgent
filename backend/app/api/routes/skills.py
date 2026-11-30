from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...core.responses import success
from ...mcp import skills

router = APIRouter(
    prefix="/skills", tags=["skills"], dependencies=[Depends(require_identity)]
)


@router.post("", status_code=201)
async def create_skill(
    request: Request, payload: Annotated[Any, Body()] = None
) -> Any:
    data = await run_in_threadpool(skills.create, request.state.identity_id, payload)
    response = success(request, data)
    response.status_code = 201
    return response


@router.get("")
async def list_skills(request: Request, include_content: bool = False) -> Any:
    data = await run_in_threadpool(
        skills.listing, request.state.identity_id, include_content
    )
    return success(request, data)


@router.get("/{skill_id}")
async def get_skill(request: Request, skill_id: str) -> Any:
    data = await run_in_threadpool(skills.detail, request.state.identity_id, skill_id)
    return success(request, data)


@router.put("/{skill_id}")
async def update_skill(
    request: Request,
    skill_id: str,
    payload: Annotated[Any, Body()] = None,
) -> Any:
    data = await run_in_threadpool(
        skills.update, request.state.identity_id, skill_id, payload
    )
    return success(request, data)


@router.delete("/{skill_id}")
async def delete_skill(request: Request, skill_id: str) -> Any:
    data = await run_in_threadpool(skills.remove, request.state.identity_id, skill_id)
    return success(request, data)
