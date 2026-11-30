from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from ...auth import service as auth_service
from ...auth.deps import require_identity_allow_pending
from ...auth.errors import AuthError, auth_required
from ...auth.security import SESSION_COOKIE_NAME
from ...core.config import settings
from ...core.responses import success

router = APIRouter(prefix="/auth", tags=["auth"])

_SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$"


class RegisterRequest(BaseModel):
    organization_name: str = Field(max_length=64)
    organization_slug: str = Field(
        min_length=3, max_length=32, pattern=_SLUG_PATTERN
    )

    @field_validator("organization_name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        name = value.strip()
        if len(name) < 2 or len(name) > 64:
            raise ValueError("organization_name must be 2-64 characters")
        return name


class LoginRequest(BaseModel):
    organization_slug: str = Field(min_length=1, max_length=32)
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(max_length=1024)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(min_length=8, max_length=1024)
    confirm_password: str = Field(max_length=1024)


def _set_session_cookie(response: Any, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="strict",
        path="/",
        secure=settings.auth_cookie_secure,
        max_age=settings.auth_session_ttl_seconds,
    )


@router.post("/register")
async def register(request: Request, payload: RegisterRequest) -> Any:
    data = await run_in_threadpool(
        auth_service.register, payload.organization_name, payload.organization_slug
    )
    return success(request, data)


@router.post("/login")
async def login(request: Request, payload: LoginRequest) -> Any:
    data, token = await run_in_threadpool(
        auth_service.login,
        payload.organization_slug,
        payload.username,
        payload.password,
    )
    response = success(request, data)
    _set_session_cookie(response, token)
    return response


@router.get("/me")
async def me(
    request: Request,
    _: Annotated[str, Depends(require_identity_allow_pending)],
) -> Any:
    data = getattr(request.state, "auth_data", None)
    if not isinstance(data, dict):
        raise auth_required()
    return success(request, data)


@router.post("/change-password")
async def change_password(
    request: Request,
    payload: ChangePasswordRequest,
    _: Annotated[str, Depends(require_identity_allow_pending)],
) -> Any:
    if payload.new_password != payload.confirm_password:
        raise AuthError(422, "PASSWORD_MISMATCH", "两次输入的新密码不一致")
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    data = await run_in_threadpool(
        auth_service.change_password,
        token,
        payload.current_password,
        payload.new_password,
    )
    request.state.auth_data = data
    return success(request, data)


@router.post("/logout")
async def logout(
    request: Request,
    _: Annotated[Any, Body()] = None,
) -> Any:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        await run_in_threadpool(auth_service.logout, token)
    response = success(request, {})
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/",
        samesite="strict",
        secure=settings.auth_cookie_secure,
    )
    return response
