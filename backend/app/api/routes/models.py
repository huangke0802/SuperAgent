from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...core.responses import success
from ...models import service as model_service
from ...models.errors import model_admin_required

router = APIRouter(prefix="/models", tags=["models"], dependencies=[Depends(require_identity)])


class CreateProviderRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: str = Field(default="official", min_length=1, max_length=16)
    vendor: str = Field(default="", max_length=64)
    protocol: str = Field(min_length=1, max_length=32)
    base_url: str = Field(min_length=1, max_length=512)
    models_url: str | None = Field(default=None, max_length=512)
    api_key: str = Field(min_length=1, max_length=512)
    model_source: str | None = Field(default=None, max_length=16)


class UpdateProviderRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    base_url: str | None = Field(default=None, max_length=512)
    models_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    model_source: str | None = Field(default=None, max_length=16)
    protocol: str | None = Field(default=None, min_length=1, max_length=32)
    vendor: str | None = Field(default=None, max_length=64)


class CreateBindingRequest(BaseModel):
    cli_key: str = Field(min_length=1, max_length=32)
    provider_id: str = Field(min_length=1, max_length=32)
    priority: int = Field(default=0, ge=-1000, le=1000)
    enabled: bool = True


class UpdateBindingRequest(BaseModel):
    priority: int | None = Field(default=None, ge=-1000, le=1000)
    enabled: bool | None = None
    default_model_id: str | None = Field(default=None, max_length=32)


class SelectionRequest(BaseModel):
    cli_key: str = Field(min_length=1, max_length=32)
    binding_id: str = Field(min_length=1, max_length=32)
    model_ref: str = Field(min_length=1, max_length=191)
    session_id: str | None = Field(default=None, max_length=32)


async def require_model_admin(request: Request) -> None:
    data = getattr(request.state, "auth_data", None)
    if not isinstance(data, dict) or data.get("is_admin") is not True:
        raise model_admin_required()


@router.get("/cli-engines")
async def cli_engines(request: Request) -> Any:
    return success(request, await run_in_threadpool(model_service.list_cli_engines))


@router.post("/cli-engines/{key}/check", dependencies=[Depends(require_model_admin)])
async def check_cli_engine(request: Request, key: str) -> Any:
    return success(request, await run_in_threadpool(model_service.check_cli_engine, key))


@router.get("/providers")
async def list_providers(
    request: Request, identity: Annotated[str, Depends(require_identity)]
) -> Any:
    return success(request, await run_in_threadpool(model_service.list_providers, identity))


@router.post("/providers", dependencies=[Depends(require_model_admin)])
async def create_provider(
    request: Request,
    payload: CreateProviderRequest,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    data = await run_in_threadpool(
        model_service.create_provider, identity, payload.model_dump(exclude_unset=True)
    )
    return success(request, data)


@router.patch("/providers/{provider_id}", dependencies=[Depends(require_model_admin)])
async def update_provider(
    request: Request,
    provider_id: str,
    payload: UpdateProviderRequest,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    data = await run_in_threadpool(
        model_service.update_provider,
        identity,
        provider_id,
        payload.model_dump(exclude_unset=True),
    )
    return success(request, data)


@router.delete("/providers/{provider_id}", dependencies=[Depends(require_model_admin)])
async def delete_provider(
    request: Request,
    provider_id: str,
    identity: Annotated[str, Depends(require_identity)],
    _: Annotated[Any, Body()] = None,
) -> Any:
    return success(
        request,
        await run_in_threadpool(model_service.delete_provider, identity, provider_id),
    )


@router.post("/providers/{provider_id}/refresh", dependencies=[Depends(require_model_admin)])
async def refresh_provider(
    request: Request,
    provider_id: str,
    identity: Annotated[str, Depends(require_identity)],
    _: Annotated[Any, Body()] = None,
) -> Any:
    return success(
        request,
        await run_in_threadpool(model_service.refresh_provider, identity, provider_id),
    )


@router.get("/providers/{provider_id}/models")
async def provider_models(
    request: Request,
    provider_id: str,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    return success(
        request,
        await run_in_threadpool(model_service.models_for_provider, identity, provider_id),
    )


@router.get("/bindings")
async def list_bindings(
    request: Request, identity: Annotated[str, Depends(require_identity)]
) -> Any:
    return success(request, await run_in_threadpool(model_service.list_bindings, identity))


@router.post("/bindings", dependencies=[Depends(require_model_admin)])
async def create_binding(
    request: Request,
    payload: CreateBindingRequest,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    data = await run_in_threadpool(
        model_service.create_binding, identity, payload.model_dump(exclude_unset=True)
    )
    return success(request, data)


@router.patch("/bindings/{binding_id}", dependencies=[Depends(require_model_admin)])
async def update_binding(
    request: Request,
    binding_id: str,
    payload: UpdateBindingRequest,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    data = await run_in_threadpool(
        model_service.update_binding,
        identity,
        binding_id,
        payload.model_dump(exclude_unset=True),
    )
    return success(request, data)


@router.delete("/bindings/{binding_id}", dependencies=[Depends(require_model_admin)])
async def delete_binding(
    request: Request,
    binding_id: str,
    identity: Annotated[str, Depends(require_identity)],
    _: Annotated[Any, Body()] = None,
) -> Any:
    return success(
        request,
        await run_in_threadpool(model_service.delete_binding, identity, binding_id),
    )


@router.get("/selections")
async def list_selections(
    request: Request, identity: Annotated[str, Depends(require_identity)]
) -> Any:
    return success(request, await run_in_threadpool(model_service.list_selections, identity))


@router.post("/selections")
async def set_selection(
    request: Request,
    payload: SelectionRequest,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    if not payload.session_id:
        auth_data = getattr(request.state, "auth_data", None)
        if auth_data is not None and auth_data.get("is_admin") is not True:
            raise model_admin_required()
    data = await run_in_threadpool(
        model_service.set_selection, identity, payload.model_dump(exclude_unset=True)
    )
    return success(request, data)
