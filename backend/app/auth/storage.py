"""Synchronous database access for organizations, users and sessions."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import or_, select

from ..db.ids import new_id
from ..db.models import AuthSession, Organization, User
from .security import hash_session_token


def organization_by_slug(db, slug: str) -> Organization | None:  # noqa: ANN001
    return db.scalar(select(Organization).where(Organization.slug == slug))


def organization_by_identity(db, identity_id: str) -> Organization | None:  # noqa: ANN001
    return db.scalar(select(Organization).where(Organization.identity_id == identity_id))


def user_by_username(
    db, organization_id: str, username: str  # noqa: ANN001
) -> User | None:
    normalized = username.strip().lower()
    return db.scalar(
        select(User).where(
            User.organization_id == organization_id,
            or_(
                User.username_normalized == normalized,
                User.username == username,
            ),
        )
    )


def user_by_id(db, user_id: str) -> User | None:  # noqa: ANN001
    return db.scalar(select(User).where(User.id == user_id))


def create_organization(
    db, name: str, slug: str, identity_id: str, now: datetime  # noqa: ANN001
) -> Organization:
    row = Organization(
        id=new_id(),
        name=name,
        slug=slug,
        identity_id=identity_id,
        created_at=now,
    )
    db.add(row)
    db.flush()
    return row


def create_user(
    db,  # noqa: ANN001
    organization_id: str,
    username: str,
    password_hash: str,
    *,
    company_id: str | None = None,
    display_name: str | None = None,
    company_role: str | None = None,
    is_admin: bool = True,
    must_change_password: bool = True,
    now: datetime,
) -> User:
    row = User(
        id=new_id(),
        organization_id=organization_id,
        company_id=company_id or organization_id,
        username=username,
        username_normalized=username.strip().lower(),
        display_name=display_name or username,
        company_role=company_role or ("admin" if is_admin else "member"),
        password_hash=password_hash,
        is_admin=is_admin,
        must_change_password=must_change_password,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def create_session(
    db,  # noqa: ANN001
    user_id: str,
    token: str,
    expires_at: datetime,
    now: datetime,
    *,
    company_id: str,
    auth_version: int = 1,
    csrf_token: str,
) -> AuthSession:
    digest = hash_session_token(token)
    row = AuthSession(
        id=new_id(),
        token_hash=digest,
        token_digest=digest,
        company_id=company_id,
        user_id=user_id,
        auth_version=auth_version,
        csrf_token=csrf_token,
        expires_at=expires_at,
        last_activity_at=now,
        revoked_at=None,
        created_at=now,
    )
    db.add(row)
    return row


def active_session(
    db, token: str, now: datetime  # noqa: ANN001
) -> tuple[AuthSession, User, Organization] | None:
    token_hash = hash_session_token(token)
    session = db.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == token_hash,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
    )
    if session is None:
        return None
    user = user_by_id(db, session.user_id)
    if (
        user is None
        or user.status != "active"
        or user.company_id != session.company_id
        or session.auth_version != user.auth_version
    ):
        return None
    organization = db.scalar(
        select(Organization).where(
            Organization.id == user.organization_id, Organization.status == "active"
        )
    )
    if organization is None:
        return None
    return session, user, organization


def revoke_session(db, token: str, now: datetime) -> None:  # noqa: ANN001
    token_hash = hash_session_token(token)
    session = db.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == token_hash, AuthSession.revoked_at.is_(None)
        )
    )
    if session is not None:
        session.revoked_at = now


def revoke_other_sessions(
    db, user_id: str, keep_token: str, now: datetime  # noqa: ANN001
) -> None:
    """Revoke every session of this user except the one making the request."""
    keep_hash = hash_session_token(keep_token)
    sessions = db.scalars(
        select(AuthSession).where(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.token_hash != keep_hash,
        )
    ).all()
    for session in sessions:
        session.revoked_at = now
