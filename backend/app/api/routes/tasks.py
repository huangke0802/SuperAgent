from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...core.responses import success
from ...tasks.config import EVENTS_PAGE_DEFAULT, EVENTS_PAGE_MAX
from ...tasks.errors import TaskError
from ...tasks.service import TaskService

router = APIRouter(tags=["tasks"], dependencies=[Depends(require_identity)])


def service_for(request: Request) -> TaskService:
    service: TaskService | None = getattr(request.app.state, "tasks", None)
    if service is None:
        raise TaskError(503, "SERVICE_UNAVAILABLE", "任务服务尚未就绪")
    return service


@router.post("/tasks", status_code=201)
async def create_task(request: Request, payload: Annotated[Any, Body()] = None) -> Any:
    """Queue a task. Only its goal, acceptance criteria and template reach the CLI."""
    service = service_for(request)
    data = await run_in_threadpool(service.create, payload)
    # Committed: wake the scheduler now instead of waiting for the next scan.
    service.wake()
    response = success(request, data)
    response.status_code = 201
    return response


@router.get("/tasks")
async def list_tasks(request: Request) -> Any:
    return success(request, await run_in_threadpool(service_for(request).listing))


@router.get("/tasks/{task_id}")
async def get_task(request: Request, task_id: str) -> Any:
    return success(request, await run_in_threadpool(service_for(request).detail, task_id))


@router.get("/tasks/{task_id}/events")
async def task_events(
    request: Request,
    task_id: str,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=EVENTS_PAGE_MAX)] = EVENTS_PAGE_DEFAULT,
) -> Any:
    """Saved events after `cursor`, in ascending sequence. `next_cursor` is null on the last page."""
    return success(
        request,
        await run_in_threadpool(service_for(request).events, task_id, cursor, limit),
    )


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    request: Request,
    task_id: str,
    _: Annotated[Any, Body()] = None,
) -> Any:
    """Cancel a queued task or ask a running one to stop.

    `accepted` says the stop was recorded. A running task then shows
    `stop_requested` until the exit is confirmed.
    """
    return success(request, await service_for(request).cancel(task_id))


@router.get("/input-templates")
async def input_templates(request: Request) -> Any:
    return success(request, await run_in_threadpool(service_for(request).templates))


@router.get("/tasks/{task_id}/artifacts")
async def task_artifacts(request: Request, task_id: str) -> Any:
    return success(request, await run_in_threadpool(service_for(request).artifacts, task_id))


@router.get("/tasks/{task_id}/artifacts/{artifact_id}/content")
async def artifact_content(request: Request, task_id: str, artifact_id: str) -> Any:
    """Download a delivered file. Always an attachment: HTML is never executed."""
    payload, path = await run_in_threadpool(
        service_for(request).artifact_file, task_id, artifact_id
    )
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=payload["name"],
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "no-store",
        },
    )


@router.get("/tasks/{task_id}/artifacts/{artifact_id}/preview")
async def artifact_preview(request: Request, task_id: str, artifact_id: str) -> Any:
    """Text of a delivered file, size-limited. Binary files explain why they have none."""
    return success(
        request,
        await run_in_threadpool(
            service_for(request).artifact_preview, task_id, artifact_id
        ),
    )


@router.post("/tasks/{task_id}/review")
async def review_task(
    request: Request, task_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    """Record the employee's review. It never changes how the run ended."""
    service = service_for(request)
    return success(request, await run_in_threadpool(service.review, task_id, payload))
