"""Company user administration and the minimal in-company directory."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from ..auth import storage as auth_storage
from ..auth.security import hash_password
from ..authz.guard import COMPANY_ADMIN, ResourceRef, authorize
from ..db import session as db_session
from ..db.models import Organization, User
from .common import (
    body_object,
    check_version,
    conflict,
    idempotent,
    invalid,
    iso_tz,
    new_id,
    principal_for,
    text_field,
)

_ADMIN_FIELDS = {"request_id", "username", "display_name", "company_role", "status", "email"}
_PATCH_FIELDS = {"request_id", "expected_version", "display_name", "company_role", "status", "email"}


def _company(db, company_id: str) -> Organization:
    row = db.scalar(
        select(Organization).where(
            Organization.id == company_id, Organization.status == "active"
        )
    )
    if row is None:
        raise invalid("company_id", "公司不可用")
    return row


def _admin_count(db, principal) -> int:  # noqa: ANN001
    value = db.scalar(
        select(func.count(User.id)).where(
            User.company_id == principal.company_id,
            User.status == "active",
            User.company_role == "admin",
            User.is_admin.is_(True),
        )
    )
    return int(value or 0)


def _user_payload(user: User, *, viewer_is_admin: bool, active_admin_count: int = 2) -> dict[str, Any]:
    if user.company_role in {"admin", "member"}:
        role = "admin" if user.company_role == "admin" and user.is_admin else "member"
    else:
        role = "admin" if user.is_admin else "member"
    is_last = bool(
        user.status == "active" and role == "admin" and active_admin_count <= 1
    )
    return {
        "user_id": user.id,
        "username": user.username,
        "display_name": user.display_name or user.username,
        "company_id": user.company_id,
        "company_role": role,
        "status": user.status,
        "auth_version": int(user.auth_version or 1),
        "version": int(user.version or 1),
        "expected_version": int(user.version or 1),
        "email": user.email,
        "created_at": iso_tz(user.created_at),
        "updated_at": iso_tz(user.updated_at),
        "is_admin": role == "admin",
        "is_last_admin": is_last,
        "can_edit": viewer_is_admin,
        "can_disable": viewer_is_admin and not is_last,
        "actions": ["view", "edit", "disable"] if viewer_is_admin else ["view"],
    }


def list_users(request) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        authorize(
            principal=principal,
            resource=ResourceRef("users", principal.company_id, principal.company_id),
            action="list",
            roles=set(),
            allowed_roles={COMPANY_ADMIN},
        )
        _company(db, principal.company_id)
        rows = db.scalars(
            select(User).where(User.company_id == principal.company_id).order_by(User.created_at, User.id)
        ).all()
        return {
            "users": [
                _user_payload(row, viewer_is_admin=True, active_admin_count=_admin_count(db, principal))
                for row in rows
            ]
        }


def create_user(request, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _ADMIN_FIELDS)
    username = text_field(body.get("username"), "username", min_len=1, max_len=64)
    display_name = text_field(body.get("display_name") or username, "display_name", min_len=1, max_len=100)
    role = body.get("company_role", "member")
    if role not in {"admin", "member"}:
        raise invalid("company_role")
    status = body.get("status", "active")
    if status not in {"active", "disabled"}:
        raise invalid("status")
    email = body.get("email")
    if email is not None and not isinstance(email, str):
        raise invalid("email")
    now = datetime.now(timezone.utc)

    def produce() -> dict[str, Any]:
        company = _company(db, principal.company_id)
        if auth_storage.user_by_username(db, company.id, str(username)) is not None:
            raise conflict("user_exists", "同公司用户名已存在")
        temporary_password = secrets.token_urlsafe(12)
        row = auth_storage.create_user(
            db,
            company.id,
            str(username),
            hash_password(temporary_password),
            company_id=company.id,
            display_name=str(display_name),
            company_role=str(role),
            is_admin=role == "admin",
            must_change_password=True,
            now=now,
        )
        row.status = str(status)
        row.email = email or None
        db.flush()
        return {
            "user": _user_payload(
                row, viewer_is_admin=True, active_admin_count=_admin_count(db, principal)
            ),
            "temporary_password": temporary_password,
        }

    with db_session.SessionLocal() as db, db.begin():
        authorize(
            principal=principal,
            resource=ResourceRef("users", principal.company_id, principal.company_id),
            action="create",
            roles=set(),
            allowed_roles={COMPANY_ADMIN},
        )
        return idempotent(
            db,
            principal=principal,
            scope="admin:user:create",
            payload=body,
            produce=produce,
            now=now,
        )


def patch_user(request, user_id: str, payload: object) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    body = body_object(payload, _PATCH_FIELDS, {"expected_version"})
    expected = body.get("expected_version")
    if not isinstance(expected, int) or isinstance(expected, bool):
        raise invalid("expected_version")
    role = body.get("company_role")
    if role is not None and role not in {"admin", "member"}:
        raise invalid("company_role")
    status = body.get("status")
    if status is not None and status not in {"active", "disabled"}:
        raise invalid("status")
    display_name = body.get("display_name")
    if display_name is not None:
        display_name = text_field(display_name, "display_name", min_len=1, max_len=100)
    email = body.get("email")
    if email is not None and not isinstance(email, str):
        raise invalid("email")
    now = datetime.now(timezone.utc)

    def produce() -> dict[str, Any]:
        rows = db.scalars(
            select(User).where(User.company_id == principal.company_id).with_for_update()
        ).all()
        row = next((item for item in rows if item.id == user_id), None)
        if row is None:
            raise invalid("user_id", "用户不存在")
        check_version(int(row.version or 1), expected)
        current_role = (
            "admin" if row.company_role == "admin" and row.is_admin else "member"
        )
        current_status = row.status
        next_role = role or current_role
        next_status = status or current_status
        if current_role == "admin" and current_status == "active" and (
            next_role != "admin" or next_status != "active"
        ):
            # Only removing an active admin can leave the company without one.
            admins = _admin_count(db, principal)
            if admins <= 1:
                if row.id == principal.user_id:
                    raise conflict("last_admin", "不能降级或停用自己：公司是最后一名管理员")
                raise conflict("last_admin", "公司至少保留一名启用管理员")
        row.company_role = str(next_role)
        row.is_admin = next_role == "admin"
        row.status = str(next_status)
        if display_name is not None:
            row.display_name = str(display_name)
        if email is not None:
            row.email = email or None
        row.version = int(row.version or 1) + 1
        if next_role != current_role or next_status != current_status:
            # A role or status change ends the user's sessions; a name edit does not.
            row.auth_version = int(row.auth_version or 1) + 1
        row.updated_at = now
        db.flush()
        return {
            "user": _user_payload(
                row, viewer_is_admin=True, active_admin_count=_admin_count(db, principal)
            )
        }

    with db_session.SessionLocal() as db, db.begin():
        authorize(
            principal=principal,
            resource=ResourceRef("users", principal.company_id, principal.company_id),
            action="edit",
            roles=set(),
            allowed_roles={COMPANY_ADMIN},
        )
        _company(db, principal.company_id)
        return idempotent(
            db,
            principal=principal,
            scope=f"admin:user:{user_id}:patch",
            payload=body,
            produce=produce,
            now=now,
        )


def directory(request) -> dict[str, Any]:  # noqa: ANN001
    principal = principal_for(request)
    with db_session.SessionLocal() as db:
        _company(db, principal.company_id)
        rows = db.scalars(
            select(User).where(
                User.company_id == principal.company_id, User.status == "active"
            )
        ).all()
        return {
            "users": [
                {
                    "user_id": row.id,
                    "username": row.username,
                    "display_name": row.display_name or row.username,
                    "company_id": row.company_id,
                    "company_role": row.company_role,
                    "status": row.status,
                }
                for row in rows
            ]
        }
