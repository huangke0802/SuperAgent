from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...connectors.errors import ConnectorError
from ...core.responses import success
from ...integrations.service import IntegrationService

router = APIRouter(
    prefix="/admin/integrations",
    tags=["integrations"],
    dependencies=[Depends(require_identity)],
)

_service = IntegrationService()


def _require_admin(request: Request) -> None:
    """Auth-disabled teaching deployments keep the legacy single identity."""
    data = getattr(request.state, "auth_data", None)
    if data is not None and data.get("is_admin") is not True:
        raise ConnectorError(403, "ADMIN_REQUIRED", "只有管理员可以配置连接")


def _base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


@router.get("")
async def list_integrations(request: Request) -> Any:
    _require_admin(request)
    data = await run_in_threadpool(
        _service.list, request.state.identity_id, _base_url(request)
    )
    return success(request, data)


@router.put("/{key}")
async def update_integration(
    request: Request,
    key: str,
    payload: Annotated[Any, Body()] = None,
) -> Any:
    _require_admin(request)
    data = await run_in_threadpool(
        _service.update,
        request.state.identity_id,
        request.state.identity_id,
        key,
        payload,
        _base_url(request),
    )
    return success(request, data)
