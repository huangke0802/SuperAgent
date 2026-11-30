from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request
from starlette.concurrency import run_in_threadpool

from ...automation.config import RUNS_PAGE_DEFAULT, RUNS_PAGE_MAX
from ...automation.errors import AutomationError
from ...automation.service import AutomationService
from ...auth.deps import require_identity
from ...core.responses import success

router = APIRouter(tags=["automations"], dependencies=[Depends(require_identity)])


def service_for(request: Request) -> AutomationService:
    service: AutomationService | None = getattr(request.app.state, "automations", None)
    if service is None:
        raise AutomationError(503, "SERVICE_UNAVAILABLE", "自动化服务尚未就绪")
    return service


@router.post("/automations", status_code=201)
async def create_automation(request: Request, payload: Annotated[Any, Body()] = None) -> Any:
    data = await run_in_threadpool(service_for(request).create, payload)
    response = success(request, data)
    response.status_code = 201
    return response


@router.get("/automations")
async def list_automations(request: Request) -> Any:
    return success(request, await run_in_threadpool(service_for(request).listing))


@router.post("/automations/preview")
async def preview_automation(request: Request, payload: Annotated[Any, Body()] = None) -> Any:
    return success(request, await run_in_threadpool(service_for(request).preview, payload))


@router.get("/automations/{automation_id}")
async def get_automation(request: Request, automation_id: str) -> Any:
    return success(
        request, await run_in_threadpool(service_for(request).detail, automation_id)
    )


@router.put("/automations/{automation_id}")
async def update_automation(
    request: Request, automation_id: str, payload: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request,
        await run_in_threadpool(service_for(request).update, automation_id, payload),
    )


@router.post("/automations/{automation_id}/enable")
async def enable_automation(
    request: Request, automation_id: str, _: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request, await run_in_threadpool(service_for(request).enable, automation_id)
    )


@router.post("/automations/{automation_id}/disable")
async def disable_automation(
    request: Request, automation_id: str, _: Annotated[Any, Body()] = None
) -> Any:
    return success(
        request, await run_in_threadpool(service_for(request).disable, automation_id)
    )


@router.get("/automations/{automation_id}/runs")
async def automation_runs(
    request: Request,
    automation_id: str,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=RUNS_PAGE_MAX)] = RUNS_PAGE_DEFAULT,
) -> Any:
    return success(
        request,
        await run_in_threadpool(service_for(request).runs, automation_id, cursor, limit),
    )


@router.post("/automations/{automation_id}/runs/{run_id}/resolve-overlap")
async def resolve_automation_overlap(
    request: Request,
    automation_id: str,
    run_id: str,
    payload: Annotated[Any, Body()] = None,
) -> Any:
    return success(
        request,
        await run_in_threadpool(
            service_for(request).resolve_overlap, automation_id, run_id, payload
        ),
    )
