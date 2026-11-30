from __future__ import annotations

from contextvars import ContextVar

from ..core.config import settings

# Request-scoped organization identity. Unset means "use the configured default",
# which is only valid while authentication is disabled. Background work that
# needs an identity must bind it explicitly (the automation scanner does).
current_identity: ContextVar[str | None] = ContextVar("current_identity", default=None)


def identity_for(default_identity_id: str) -> str:
    """Resolve the active identity without ever falling back to another tenant."""
    identity = current_identity.get()
    if identity is not None:
        return identity
    if settings.auth_enabled:
        raise RuntimeError("业务身份未绑定：请求上下文或后台任务没有设置 identity")
    return default_identity_id
