"""Request dependencies that resolve and scope the current identity."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ..core.config import settings
from .context import current_identity
from .errors import auth_required, password_change_required
from .security import SESSION_COOKIE_NAME
from .service import user_for_session


async def _resolve_identity(
    request: Request, *, allow_pending_password: bool
) -> AsyncIterator[str]:
    if settings.auth_enabled:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        if not token:
            raise auth_required()
        data = await run_in_threadpool(user_for_session, token)
        if data is None:
            raise auth_required()
        if data["must_change_password"] and not allow_pending_password:
            raise password_change_required()
        request.state.auth_data = data
        identity = data["identity_id"]
    else:
        identity = settings.chat_identity_id
    request.state.identity_id = identity
    context_token = current_identity.set(identity)
    try:
        yield identity
    finally:
        current_identity.reset(context_token)


async def require_identity(request: Request) -> AsyncIterator[str]:
    """Business API dependency: a valid session with its initial password changed."""
    async for identity in _resolve_identity(request, allow_pending_password=False):
        yield identity


async def require_identity_allow_pending(request: Request) -> AsyncIterator[str]:
    """Auth endpoints needed to finish the first-login password change."""
    async for identity in _resolve_identity(request, allow_pending_password=True):
        yield identity
