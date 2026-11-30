from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...core.responses import success
from ...models import service as model_service
from ...models.errors import model_admin_required
from ...models.presets import PRESETS

router = APIRouter(prefix="/models", tags=["models"], dependencies=[Depends(require_identity)])


class CreateSourceRequest(BaseModel):
    preset: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=64)
    base_url: str | None = Field(default=None, max_length=512)
    models_url: str | None = Field(default=None, max_length=512)
    api_key: str = Field(min_length=1, max_length=512)
    enabled: bool = False


class UpdateSourceRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    base_url: str | None = Field(default=None, max_length=512)
    models_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    selected_model_id: str | None = Field(default=None, max_length=191)


async def require_model_admin(request: Request) -> None:
    data = getattr(request.state, "auth_data", None)
    if not isinstance(data, dict) or data.get("is_admin") is not True:
        raise model_admin_required()


@router.get("/presets")
async def presets(request: Request) -> Any:
    return success(request, {"presets": [preset.payload() for preset in PRESETS]})


@router.get("/sources")
async def list_sources(
    request: Request, identity: Annotated[str, Depends(require_identity)]
) -> Any:
    return success(request, await run_in_threadpool(model_service.list_sources, identity))


@router.post("/sources", dependencies=[Depends(require_model_admin)])
async def create_source(
    request: Request,
    payload: CreateSourceRequest,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    data = await run_in_threadpool(
        model_service.create_source, identity, payload.model_dump(exclude_unset=True)
    )
    return success(request, data)


@router.patch("/sources/{source_id}", dependencies=[Depends(require_model_admin)])
async def update_source(
    request: Request,
    source_id: str,
    payload: UpdateSourceRequest,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    data = await run_in_threadpool(
        model_service.update_source,
        identity,
        source_id,
        payload.model_dump(exclude_unset=True),
    )
    return success(request, data)


@router.delete("/sources/{source_id}", dependencies=[Depends(require_model_admin)])
async def delete_source(
    request: Request,
    source_id: str,
    identity: Annotated[str, Depends(require_identity)],
    _: Annotated[Any, Body()] = None,
) -> Any:
    data = await run_in_threadpool(model_service.delete_source, identity, source_id)
    return success(request, data)


@router.post("/sources/{source_id}/refresh", dependencies=[Depends(require_model_admin)])
async def refresh_source(
    request: Request,
    source_id: str,
    identity: Annotated[str, Depends(require_identity)],
    _: Annotated[Any, Body()] = None,
) -> Any:
    data = await run_in_threadpool(model_service.refresh_source, identity, source_id)
    return success(request, data)


@router.get("/sources/{source_id}/models")
async def source_models(
    request: Request,
    source_id: str,
    identity: Annotated[str, Depends(require_identity)],
) -> Any:
    return success(
        request,
        await run_in_threadpool(model_service.models_for_source, identity, source_id),
    )

