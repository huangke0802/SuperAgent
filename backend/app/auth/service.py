"""Authentication operations: registration, login, sessions and bootstrap."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..core.config import settings
from ..db import session as db_session
from ..db.models import AuthSession, Organization, User, utc_now
from . import storage
from .errors import (
    AuthError,
    invalid_credentials,
    invalid_current_password,
    organization_exists,
)
from .security import hash_password, new_session_token, verify_password

logger = logging.getLogger("superagent.auth")


def user_payload(user: User, organization: Organization, session: AuthSession | None = None) -> dict[str, Any]:
    """The one user shape shared by login, /me, deps and change-password.

    Session identifiers are included for the authorization layer only; session
    tokens and password hashes never appear here.
    """
    if user.company_role in {"admin", "member"}:
        role = "admin" if user.company_role == "admin" and user.is_admin else "member"
    else:
        role = "admin" if user.is_admin else "member"
    data = {
        "user_id": user.id,
        "username": user.username,
        "display_name": user.display_name or user.username,
        "organization_id": organization.id,
        "company_id": user.company_id or organization.id,
        "company_role": role,
        "organization_slug": organization.slug,
        "organization_name": organization.name,
        "is_admin": role == "admin",
        "identity_id": organization.identity_id,
        "status": user.status,
        "auth_version": int(user.auth_version or 1),
        "must_change_password": bool(user.must_change_password),
    }
    if session is not None:
        data["session_id"] = session.id
        data["csrf_token"] = session.csrf_token
    return data


def register(organization_name: str, organization_slug: str) -> dict[str, Any]:
    """Create one organization and its admin. Returns the one-time password."""
    now = utc_now()
    temporary_password = secrets.token_urlsafe(12)
    password_hash = hash_password(temporary_password)
    try:
        with db_session.SessionLocal() as db, db.begin():
            if storage.organization_by_slug(db, organization_slug) is not None:
                raise organization_exists()
            organization = storage.create_organization(
                db,
                name=organization_name,
                slug=organization_slug,
                identity_id=organization_slug,
                now=now,
            )
            storage.create_user(
                db,
                organization.id,
                organization_slug,
                password_hash,
                company_id=organization.id,
                display_name=organization_name,
                company_role="admin",
                is_admin=True,
                must_change_password=True,
                now=now,
            )
    except IntegrityError:
        # Unique constraints are the authority under concurrency. Never include
        # the conflicting value: that would disclose another organization.
        raise organization_exists() from None
    return {
        "organization_id": organization.id,
        "organization_slug": organization.slug,
        "organization_name": organization.name,
        "username": organization_slug,
        "temporary_password": temporary_password,
    }


def login(organization_slug: str, username: str, password: str) -> tuple[dict[str, Any], str]:
    """Verify credentials and issue one session. Failures are indistinguishable."""
    now = utc_now()
    with db_session.SessionLocal() as db, db.begin():
        organization = storage.organization_by_slug(db, organization_slug)
        user = (
            storage.user_by_username(db, organization.id, username)
            if organization is not None
            else None
        )
        if user is None or not verify_password(password, user.password_hash):
            raise invalid_credentials()
        token = new_session_token()
        session = storage.create_session(
            db,
            user.id,
            token,
            now + timedelta(seconds=settings.auth_session_ttl_seconds),
            now,
            company_id=user.company_id or organization.id,
            auth_version=int(user.auth_version or 1),
            csrf_token=secrets.token_urlsafe(32),
        )
        data = user_payload(user, organization, session)
        # First successful login gets one private SuperAgent; the key keeps
        # retries and later logins from creating a second one.
        from ..authz.guard import Principal
        from ..collaboration.agents import ensure_personal_agent

        ensure_personal_agent(
            db,
            Principal(company_id=user.company_id or organization.id, user_id=user.id),
            now,
        )
    return data, token


def user_for_session(token: str) -> dict[str, Any] | None:
    """Return the current user for a live, unrevoked session token."""
    with db_session.SessionLocal() as db:
        found = storage.active_session(db, token, utc_now())
        if found is None:
            return None
        _, user, organization = found
        return user_payload(user, organization, found[0])


def logout(token: str) -> None:
    with db_session.SessionLocal() as db, db.begin():
        storage.revoke_session(db, token, utc_now())


def change_password(
    token: str, current_password: str, new_password: str
) -> dict[str, Any]:
    """Replace the password, clear the first-login flag, keep this session."""
    now = utc_now()
    with db_session.SessionLocal() as db, db.begin():
        found = storage.active_session(db, token, now)
        if found is None:
            raise AuthError(401, "AUTH_REQUIRED", "需要登录后访问")
        _, user, organization = found
        if not verify_password(current_password, user.password_hash):
            raise invalid_current_password()
        user.password_hash = hash_password(new_password)
        user.must_change_password = False
        user.updated_at = now
        storage.revoke_other_sessions(db, user.id, token, now)
        return user_payload(user, organization, found[0])


def bootstrap_legacy_identity() -> None:
    """Keep pre-auth data reachable: the configured default identity is an org.

    A bootstrap admin user is only created or updated when a password is
    explicitly configured. No password is ever hard-coded or logged.
    """
    if not settings.auth_enabled:
        return
    identity_id = settings.chat_identity_id
    bootstrap_password = settings.auth_bootstrap_password
    now = utc_now()
    password_hash = hash_password(bootstrap_password) if bootstrap_password else None
    try:
        with db_session.SessionLocal() as db, db.begin():
            organization = storage.organization_by_identity(db, identity_id)
            if organization is None:
                organization = storage.organization_by_slug(db, identity_id)
                if organization is None:
                    organization = storage.create_organization(
                        db, identity_id, identity_id, identity_id, now
                    )
                else:
                    organization.identity_id = identity_id
            elif organization.slug != identity_id and (
                storage.organization_by_slug(db, identity_id) is None
            ):
                organization.slug = identity_id
            if password_hash is not None and settings.auth_bootstrap_username:
                user = storage.user_by_username(
                    db, organization.id, settings.auth_bootstrap_username
                )
                if user is None:
                    storage.create_user(
                        db,
                        organization.id,
                        settings.auth_bootstrap_username,
                        password_hash,
                        is_admin=True,
                        must_change_password=True,
                        now=now,
                    )
                else:
                    user.password_hash = password_hash
                    user.must_change_password = True
                    user.updated_at = now
    except SQLAlchemyError as exc:
        # Startup must still work when the database is unavailable. Only the
        # exception type is logged, never configuration values or credentials.
        logger.warning(
            "auth bootstrap skipped",
            extra={"event_type": "auth_bootstrap", "error_type": type(exc).__name__},
        )
