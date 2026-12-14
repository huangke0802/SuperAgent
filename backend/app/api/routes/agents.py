from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...collaboration import agents as agents_service
from ...core.responses import success

router = APIRouter(tags=["agents"], dependencies=[Depends(require_identity)])


@router.get("/agents")
async def list_agents(request: Request) -> Any:
    return success(request, await run_in_threadpool(agents_service.list_agents, request))


@router.post("/agents")
async def create_agent(request: Request, payload: Annotated[Any, Body()] = None) -> Any:
    return success(request, await run_in_threadpool(agents_service.create_agent, request, payload))


@router.get("/agents/{agent_id}")
async def get_agent(request: Request, agent_id: str) -> Any:
    return success(request, await run_in_threadpool(agents_service.get_agent, request, agent_id))


@router.put("/agents/{agent_id}")
async def update_agent(
    request: Request, agent_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(agents_service.update_agent, request, agent_id, payload),
    )


@router.delete("/agents/{agent_id}")
async def delete_agent(request: Request, agent_id: str) -> Any:
    return success(request, await run_in_threadpool(agents_service.delete_agent, request, agent_id))


@router.get("/agents/{agent_id}/sessions")
async def list_sessions(request: Request, agent_id: str) -> Any:
    return success(
        request, await run_in_threadpool(agents_service.list_sessions, request, agent_id)
    )


@router.post("/agents/{agent_id}/sessions")
async def create_session(request: Request, agent_id: str) -> Any:
    return success(
        request, await run_in_threadpool(agents_service.create_session, request, agent_id)
    )


@router.post("/agents/{agent_id}/sessions/{session_id}/select")
async def select_session(request: Request, agent_id: str, session_id: str) -> Any:
    return success(
        request,
        await run_in_threadpool(
            agents_service.select_session, request, agent_id, session_id
        ),
    )


@router.post("/agents/{agent_id}/invites")
async def create_invite(
    request: Request, agent_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(agents_service.create_invite, request, agent_id, payload),
    )


@router.post("/agent-invites/{invite_id}/{action}")
async def invite_action(
    request: Request, invite_id: str, action: str, payload: Annotated[Any, Body()] = None
) -> Any:
    if action not in {"confirm", "accept", "decline", "cancel"}:
        from ...collaboration.common import invalid

        raise invalid("action")
    return success(
        request,
        await run_in_threadpool(
            agents_service.invite_action, request, invite_id, action, payload
        ),
    )


@router.get("/agents/{agent_id}/members")
async def list_members(request: Request, agent_id: str) -> Any:
    return success(
        request, await run_in_threadpool(agents_service.list_members, request, agent_id)
    )


@router.delete("/agents/{agent_id}/members/{user_id}")
async def remove_member(request: Request, agent_id: str, user_id: str) -> Any:
    return success(
        request,
        await run_in_threadpool(agents_service.remove_member, request, agent_id, user_id),
    )
