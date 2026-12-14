from __future__ import annotations

import pytest

from app.auth.errors import AuthError
from app.authz.guard import (
    COMPANY_ADMIN,
    DIRECT_MEMBER,
    OWNER,
    ResourceRef,
    authorize,
    principal_from_auth_data,
    resource_roles,
)


def test_principal_from_existing_auth_payload() -> None:
    principal = principal_from_auth_data(
        {
            "user_id": "u-1",
            "organization_id": "c-1",
            "identity_id": "tenant-1",
            "is_admin": True,
        }
    )
    assert principal.company_id == "c-1"
    assert principal.user_id == "u-1"
    assert principal.company_role == "admin"
    assert principal.is_company_admin is True


def test_missing_session_is_rejected() -> None:
    with pytest.raises(AuthError) as exc:
        principal_from_auth_data(None)
    assert exc.value.status_code == 401


def test_company_mismatch_is_not_found_before_resource_check() -> None:
    principal = principal_from_auth_data({"user_id": "u-1", "company_id": "c-1"})
    with pytest.raises(AuthError) as exc:
        authorize(
            principal=principal,
            resource=ResourceRef("project", "p-1", company_id="c-2"),
            action="read",
            roles=[OWNER],
            allowed_roles=[OWNER],
        )
    assert exc.value.status_code == 404


def test_invisible_resource_is_not_found() -> None:
    principal = principal_from_auth_data({"user_id": "u-1", "company_id": "c-1"})
    with pytest.raises(AuthError) as exc:
        authorize(
            principal=principal,
            resource=ResourceRef("agent", "a-1", company_id="c-1"),
            action="read",
            roles=[],
            allowed_roles=[OWNER, DIRECT_MEMBER],
        )
    assert exc.value.status_code == 404


def test_visible_resource_with_insufficient_action_is_forbidden() -> None:
    principal = principal_from_auth_data({"user_id": "u-1", "company_id": "c-1"})
    roles = resource_roles(principal, direct_member=True)
    with pytest.raises(AuthError) as exc:
        authorize(
            principal=principal,
            resource=ResourceRef("agent", "a-1", company_id="c-1"),
            action="invite",
            roles=roles,
            allowed_roles=[OWNER],
        )
    assert exc.value.status_code == 403


def test_company_admin_is_not_resource_owner_implicitly() -> None:
    principal = principal_from_auth_data(
        {"user_id": "u-1", "company_id": "c-1", "is_admin": True}
    )
    roles = resource_roles(principal)
    with pytest.raises(AuthError):
        authorize(
            principal=principal,
            resource=ResourceRef("chat", "s-1", company_id="c-1"),
            action="read_private",
            roles=roles,
            allowed_roles=[OWNER],
        )
    decision = authorize(
        principal=principal,
        resource=ResourceRef("user", "u-2", company_id="c-1"),
        action="manage",
        roles=roles,
        allowed_roles=[COMPANY_ADMIN],
    )
    assert COMPANY_ADMIN in decision.roles


def test_disabled_account_cannot_authorize() -> None:
    principal = principal_from_auth_data(
        {"user_id": "u-1", "company_id": "c-1", "status": "disabled"}
    )
    with pytest.raises(AuthError) as exc:
        authorize(
            principal=principal,
            resource=ResourceRef("project", "p-1", company_id="c-1"),
            action="read",
            roles=[OWNER],
            allowed_roles=[OWNER],
        )
    assert exc.value.status_code == 401
