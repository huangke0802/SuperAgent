"""One authorization entry point for section 14 resources.

Company membership is checked before resource relationships. A resource that
is invisible to the caller returns 404; a visible resource with an insufficient
action returns 403. Company admins are not resource owners by default: an API
must explicitly include ``company_admin`` in ``allowed_roles`` when a company
role is sufficient.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from ..auth.errors import AuthError

OWNER = "owner"
DIRECT_MEMBER = "direct_member"
PROJECT_MEMBER = "project_member"
COMPANY_ADMIN = "company_admin"


@dataclass(frozen=True)
class Principal:
    """Trusted identity restored from a session, never from a request body."""

    company_id: str
    user_id: str
    company_role: str = "member"
    auth_version: int = 1
    status: str = "active"
    session_id: str | None = None

    @property
    def is_company_admin(self) -> bool:
        return self.company_role == "admin"


@dataclass(frozen=True)
class ResourceRef:
    kind: str
    id: str
    company_id: str | None = None
    owner_user_id: str | None = None


@dataclass(frozen=True)
class Decision:
    principal: Principal
    resource: ResourceRef
    action: str
    roles: frozenset[str]


def principal_from_auth_data(data: dict[str, Any] | None) -> Principal:
    """Build a Principal from the identity payload produced by the auth service."""
    if not data:
        raise AuthError(401, "AUTH_REQUIRED", "需要登录后访问")
    company_id = data.get("company_id") or data.get("organization_id") or data.get("identity_id")
    user_id = data.get("user_id")
    if not company_id or not user_id:
        raise AuthError(401, "AUTH_REQUIRED", "需要登录后访问")
    role = data.get("company_role")
    if role not in {"admin", "member"}:
        role = "admin" if data.get("is_admin") else "member"
    return Principal(
        company_id=str(company_id),
        user_id=str(user_id),
        company_role=str(role),
        auth_version=int(data.get("auth_version") or 1),
        status=str(data.get("status") or "active"),
        session_id=data.get("session_id"),
    )


def resource_roles(
    principal: Principal,
    *,
    owner_user_id: str | None = None,
    direct_member: bool = False,
    project_member: bool = False,
) -> frozenset[str]:
    """Compute resource roles. Company admin is deliberately not included."""
    roles: set[str] = set()
    if owner_user_id is not None and str(owner_user_id) == principal.user_id:
        roles.add(OWNER)
    if direct_member:
        roles.add(DIRECT_MEMBER)
    if project_member:
        roles.add(PROJECT_MEMBER)
    return frozenset(roles)


def _not_found(kind: str) -> AuthError:
    return AuthError(404, "RESOURCE_NOT_FOUND", f"{kind}不存在或无权访问")


def authorize(
    *,
    principal: Principal,
    resource: ResourceRef,
    action: str,
    roles: Iterable[str],
    allowed_roles: Iterable[str],
) -> Decision:
    """Enforce company scope, visibility and action-level permissions."""
    if principal.status != "active":
        raise AuthError(401, "AUTH_REQUIRED", "账号已停用或会话无效")
    if resource.company_id is not None and resource.company_id != principal.company_id:
        raise _not_found(resource.kind)

    effective = frozenset(roles)
    allowed = frozenset(allowed_roles)
    if COMPANY_ADMIN in allowed and principal.is_company_admin:
        return Decision(principal, resource, action, effective | {COMPANY_ADMIN})
    if not effective:
        raise _not_found(resource.kind)
    if not effective.intersection(allowed):
        raise AuthError(403, "PERMISSION_DENIED", "当前账号无权执行该操作")
    return Decision(principal, resource, action, effective)
