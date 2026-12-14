from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...collaboration import projects as projects_service
from ...collaboration.common import invalid
from ...core.responses import success

router = APIRouter(tags=["projects"], dependencies=[Depends(require_identity)])


@router.get("/projects")
async def list_projects(request: Request) -> Any:
    return success(request, await run_in_threadpool(projects_service.list_projects, request))


@router.post("/projects")
async def create_project(request: Request, payload: Annotated[Any, Body()] = None) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.create_project, request, payload)
    )


@router.get("/projects/{project_id}")
async def get_project(request: Request, project_id: str) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.get_project, request, project_id)
    )


@router.patch("/projects/{project_id}")
async def patch_project(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.patch_project, request, project_id, payload),
    )


@router.post("/projects/{project_id}/invites")
async def create_invite(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.create_invite, request, project_id, payload),
    )


@router.post("/project-invites/{invite_id}/{action}")
async def invite_action(
    request: Request, invite_id: str, action: str, payload: Annotated[Any, Body()] = None
) -> Any:
    if action not in {"accept", "decline", "cancel"}:
        raise invalid("action")
    return success(
        request,
        await run_in_threadpool(
            projects_service.invite_action, request, invite_id, action, payload
        ),
    )


@router.get("/projects/{project_id}/members")
async def list_members(request: Request, project_id: str) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.list_members, request, project_id)
    )


@router.get("/projects/{project_id}/members/{user_id}")
async def get_member(request: Request, project_id: str, user_id: str) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.get_member, request, project_id, user_id),
    )


@router.delete("/projects/{project_id}/members/{user_id}")
async def remove_member(request: Request, project_id: str, user_id: str) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.remove_member, request, project_id, user_id),
    )


@router.post("/projects/{project_id}/agents/{agent_id}")
async def add_agent(request: Request, project_id: str, agent_id: str) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.add_agent, request, project_id, agent_id),
    )


@router.delete("/projects/{project_id}/agents/{agent_id}")
async def remove_agent(request: Request, project_id: str, agent_id: str) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.remove_agent, request, project_id, agent_id),
    )


@router.get("/projects/{project_id}/brief")
async def get_brief(request: Request, project_id: str) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.get_brief, request, project_id)
    )


@router.patch("/projects/{project_id}/brief")
async def patch_brief(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.patch_brief, request, project_id, payload),
    )


@router.get("/projects/{project_id}/memory")
async def list_memory(request: Request, project_id: str) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.list_memory, request, project_id)
    )


@router.post("/projects/{project_id}/memory")
async def create_memory(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.create_memory, request, project_id, payload),
    )


@router.get("/projects/{project_id}/repos")
async def list_repos(request: Request, project_id: str) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.list_repos, request, project_id)
    )


@router.post("/projects/{project_id}/repos")
async def create_repo(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.create_repo, request, project_id, payload),
    )


@router.get("/projects/{project_id}/files")
async def list_files(request: Request, project_id: str) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.list_files, request, project_id)
    )


@router.post("/projects/{project_id}/files")
async def create_file(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(projects_service.create_file, request, project_id, payload),
    )


@router.get("/projects/{project_id}/tasks")
async def list_tasks(request: Request, project_id: str) -> Any:
    return success(
        request, await run_in_threadpool(projects_service.list_tasks, request, project_id)
    )


@router.post("/projects/{project_id}/tasks")
async def create_task(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    data = await run_in_threadpool(
        projects_service.create_task, request, project_id, payload
    )
    task_service = getattr(request.app.state, "tasks", None)
    if task_service is not None:
        task_service.wake()
    return success(request, data)


@router.post("/projects/{project_id}/archive")
async def archive_project(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(
            projects_service.archive_project, request, project_id, payload
        ),
    )


@router.post("/projects/{project_id}/reopen")
async def reopen_project(
    request: Request, project_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(
            projects_service.reopen_project, request, project_id, payload
        ),
    )
