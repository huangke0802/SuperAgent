from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ...auth.deps import require_identity
from ...authz.guard import principal_from_auth_data
from ...core.responses import failure, success
from ...cost.errors import CostError
from ...cost.service import CostService

router = APIRouter(prefix="/api/v1/cost", tags=["cost"], dependencies=[Depends(require_identity)])


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CandidateCreate(_Strict):
    cli_id: str = Field(min_length=1, max_length=32)
    model_id: str = Field(min_length=1, max_length=191)
    tier: str = Field(default="standard", max_length=16)
    task_types: list[str] = Field(default_factory=list)
    priority: int = Field(default=0, ge=-1000, le=1000)
    rank: int | None = Field(default=None, ge=-1000, le=1000)
    supports_model_pin: bool = True
    supports_model_selection: bool | None = None
    data_scope: str = Field(default="company", max_length=32)
    enabled: bool = False
    description: str = Field(default="", max_length=2000)
    compatibility: str | dict[str, Any] | None = None


class CandidatePatch(_Strict):
    tier: str | None = Field(default=None, max_length=16)
    task_types: list[str] | None = None
    priority: int | None = Field(default=None, ge=-1000, le=1000)
    rank: int | None = Field(default=None, ge=-1000, le=1000)
    supports_model_pin: bool | None = None
    supports_model_selection: bool | None = None
    data_scope: str | None = Field(default=None, max_length=32)
    enabled: bool | None = None
    description: str | None = Field(default=None, max_length=2000)
    compatibility: str | dict[str, Any] | None = None


class PriceCreate(_Strict):
    candidate_id: str = Field(min_length=1, max_length=32)
    currency: str = Field(min_length=1, max_length=8)
    unit: str = Field(default="token", max_length=16)
    input_price: str | float | None = None
    output_price: str | float | None = None
    cache_price: str | float | None = None
    cache_read_price: str | float | None = None
    cache_write_price: str | float | None = None
    cache_read_in_input: bool | None = None
    cache_write_in_input: bool | None = None
    reasoning_in_output: bool | None = None
    field_version: str = Field(default="unknown", max_length=64)
    source: str = Field(default="", max_length=2000)
    effective_at: str | None = Field(default=None, max_length=64)


class RulePatch(_Strict):
    default_tier: str | None = Field(default=None, max_length=16)
    allowed_tiers: list[str] | None = None
    default_chat_candidate_id: str | None = Field(default=None, max_length=32)
    allow_user_selection: bool | None = None
    candidate_ids: list[str] | None = None
    strategy: str | None = Field(default=None, max_length=32)
    enabled: bool | None = None


class QuotaPatch(_Strict):
    unlimited: bool | None = None
    monthly_limit: int | None = Field(default=None, ge=0)
    timezone: str | None = Field(default=None, max_length=64)
    timezone_name: str | None = Field(default=None, max_length=64)
    period_start: str | None = Field(default=None, max_length=64)
    period_end: str | None = Field(default=None, max_length=64)


class ReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: Literal["settle", "release", "unknown", "conflict"]
    reason: str = Field(default="", max_length=2000)
    settled_tokens: int | None = Field(default=None, ge=0)
    reservation_version: int | None = Field(default=None, ge=1)
    request_id: str | None = Field(default=None, max_length=64)


def service_for(request: Request) -> CostService:
    service: CostService | None = getattr(request.app.state, "cost", None)
    if service is None:
        service = CostService()
        request.app.state.cost = service
    return service


def principal(request: Request) -> Any:
    return principal_from_auth_data(getattr(request.state, "auth_data", None))


def request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", "") or "")


async def run(request: Request, method: str, *args: Any, **kwargs: Any) -> Any:
    service = service_for(request)
    try:
        data = await run_in_threadpool(getattr(service, method), *args, **kwargs)
    except CostError as exc:
        return failure(request, exc.status_code, exc.code, exc.message, exc.data)
    return success(request, data)


@router.get("/candidates")
async def list_candidates(request: Request) -> Any:
    return await run(request, "list_candidates", principal(request))


@router.post("/candidates", status_code=201)
async def create_candidate(request: Request, payload: CandidateCreate) -> Any:
    return await run(
        request,
        "create_candidate",
        principal(request),
        payload.model_dump(exclude_unset=True),
        request_id=request_id(request),
    )


@router.patch("/candidates/{candidate_id}")
async def update_candidate(
    request: Request, candidate_id: str, payload: CandidatePatch
) -> Any:
    return await run(
        request,
        "update_candidate",
        principal(request),
        candidate_id,
        payload.model_dump(exclude_unset=True),
        request_id=request_id(request),
    )


@router.post("/candidates/{candidate_id}/enable")
async def enable_candidate(
    request: Request, candidate_id: str, _: Annotated[Any, Body()] = None
) -> Any:
    return await run(
        request,
        "set_candidate_enabled",
        principal(request),
        candidate_id,
        True,
        request_id=request_id(request),
    )


@router.post("/candidates/{candidate_id}/disable")
async def disable_candidate(
    request: Request, candidate_id: str, _: Annotated[Any, Body()] = None
) -> Any:
    return await run(
        request,
        "set_candidate_enabled",
        principal(request),
        candidate_id,
        False,
        request_id=request_id(request),
    )


@router.get("/prices")
async def list_prices(
    request: Request, candidate_id: Annotated[str | None, Query()] = None
) -> Any:
    return await run(request, "list_prices", principal(request), candidate_id)


@router.post("/prices", status_code=201)
async def create_price(request: Request, payload: PriceCreate) -> Any:
    return await run(
        request,
        "create_price",
        principal(request),
        payload.model_dump(exclude_unset=True),
        request_id=request_id(request),
    )


@router.get("/rules")
async def list_rules(request: Request) -> Any:
    return await run(request, "list_rules", principal(request))


@router.patch("/rules/{task_type}")
async def update_rule(request: Request, task_type: str, payload: RulePatch) -> Any:
    return await run(
        request,
        "update_rule",
        principal(request),
        task_type,
        payload.model_dump(exclude_unset=True),
        request_id=request_id(request),
    )


@router.get("/quotas")
async def list_quotas(request: Request) -> Any:
    return await run(request, "list_quotas", principal(request))


@router.get("/quotas/me")
async def my_quota(request: Request) -> Any:
    return await run(request, "my_quota", principal(request))


@router.patch("/quotas/{user_id}")
async def update_quota(request: Request, user_id: str, payload: QuotaPatch) -> Any:
    return await run(
        request,
        "update_quota",
        principal(request),
        user_id,
        payload.model_dump(exclude_unset=True),
        request_id=request_id(request),
    )


@router.get("/reservations")
async def list_reservations(request: Request) -> Any:
    return await run(request, "list_reservations", principal(request))


@router.post("/reservations/{reservation_id}/reconcile")
async def reconcile_reservation(
    request: Request, reservation_id: str, payload: ReconcileRequest
) -> Any:
    data = payload.model_dump(exclude_unset=True)
    idem = data.get("request_id") or request_id(request)
    return await run(
        request,
        "reconcile",
        principal(request),
        reservation_id,
        data,
        request_id=idem,
    )


@router.get("/usage")
async def usage(
    request: Request,
    user_id: Annotated[str | None, Query()] = None,
    project_id: Annotated[str | None, Query()] = None,
    agent_id: Annotated[str | None, Query()] = None,
    model: Annotated[str | None, Query()] = None,
    start: Annotated[str | None, Query(alias="from")] = None,
    end: Annotated[str | None, Query(alias="to")] = None,
) -> Any:
    filters = {
        "user_id": user_id,
        "project_id": project_id,
        "agent_id": agent_id,
        "model": model,
        "from": start,
        "to": end,
    }
    return await run(
        request,
        "usage",
        principal(request),
        {key: value for key, value in filters.items() if value is not None},
    )


@router.get("/audit")
async def audit(
    request: Request,
    action: Annotated[str | None, Query()] = None,
    actor: Annotated[str | None, Query()] = None,
    start: Annotated[str | None, Query(alias="from")] = None,
    end: Annotated[str | None, Query(alias="to")] = None,
) -> Any:
    filters = {
        "action": action,
        "actor": actor,
        "from": start,
        "to": end,
    }
    return await run(
        request,
        "audit",
        principal(request),
        {key: value for key, value in filters.items() if value is not None},
    )
