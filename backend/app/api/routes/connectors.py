from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...connectors.service import ConnectorService
from ...core.responses import success

router = APIRouter(
    prefix="/connectors", tags=["connectors"], dependencies=[Depends(require_identity)]
)

_service = ConnectorService()


@router.post("", status_code=201)
async def create_connector(
    request: Request, payload: Annotated[Any, Body()] = None
) -> Any:
    """Create a connector. It starts disabled and is enabled separately."""
    data = await run_in_threadpool(
        _service.create, request.state.identity_id, request.state.identity_id, payload
    )
    response = success(request, data)
    response.status_code = 201
    return response


@router.get("")
async def list_connectors(request: Request) -> Any:
    data = await run_in_threadpool(
        _service.listing, request.state.identity_id, request.state.identity_id
    )
    return success(request, data)


@router.get("/{connector_id}")
async def get_connector(request: Request, connector_id: str) -> Any:
    data = await run_in_threadpool(
        _service.detail,
        request.state.identity_id,
        request.state.identity_id,
        connector_id,
    )
    return success(request, data)


@router.put("/{connector_id}")
async def update_connector(
    request: Request,
    connector_id: str,
    payload: Annotated[Any, Body()] = None,
) -> Any:
    data = await run_in_threadpool(
        _service.update,
        request.state.identity_id,
        request.state.identity_id,
        connector_id,
        payload,
    )
    return success(request, data)


@router.post("/{connector_id}/enable")
async def enable_connector(request: Request, connector_id: str) -> Any:
    data = await run_in_threadpool(
        _service.set_enabled,
        request.state.identity_id,
        request.state.identity_id,
        connector_id,
        True,
    )
    return success(request, data)


@router.post("/{connector_id}/disable")
async def disable_connector(request: Request, connector_id: str) -> Any:
    data = await run_in_threadpool(
        _service.set_enabled,
        request.state.identity_id,
        request.state.identity_id,
        connector_id,
        False,
    )
    return success(request, data)


@router.delete("/{connector_id}")
async def delete_connector(request: Request, connector_id: str) -> Any:
    data = await run_in_threadpool(
        _service.remove, request.state.identity_id, request.state.identity_id, connector_id
    )
    return success(request, data)


@router.put("/{connector_id}/credential")
async def save_credential(
    request: Request,
    connector_id: str,
    payload: Annotated[Any, Body()] = None,
) -> Any:
    """Store or replace the current identity's token. The token is not returned."""
    data = await run_in_threadpool(
        _service.save_credential,
        request.state.identity_id,
        request.state.identity_id,
        connector_id,
        payload,
    )
    return success(request, data)


@router.delete("/{connector_id}/credential")
async def revoke_credential(request: Request, connector_id: str) -> Any:
    """Revoke the current identity's token locally. Not a remote revocation."""
    data = await run_in_threadpool(
        _service.revoke_credential,
        request.state.identity_id,
        request.state.identity_id,
        connector_id,
    )
    return success(request, data)


@router.post("/{connector_id}/test")
async def test_connector(request: Request, connector_id: str) -> Any:
    """Initialize the protocol and discover the tools. No business tool is called."""
    data = await _service.test(
        request.state.identity_id, request.state.identity_id, connector_id
    )
    return success(request, data)
