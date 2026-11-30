from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Annotated, Any, Generator

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from starlette.concurrency import run_in_threadpool

from app.automation.config import AutomationConfig
from app.auth import service as auth_service
from app.chat.service import ActiveTurn
from app.auth.deps import require_identity_allow_pending
from app.auth.security import (
    SESSION_COOKIE_NAME,
    hash_session_token,
    verify_password,
)
from app.core.config import settings
from app.core.responses import success
from app.db import session as db_session
from app.db.base import Base
from app.db.models import AuthSession, Organization, User
from app.main import create_app
from tests.conftest import auth_disabled_by_default
from tests.task_helpers import idle_worker, new_task

AUTH = "/api/v1/auth"
CSRF_HEADERS = {"X-Requested-With": "SuperAgent"}
INVALID_CREDENTIALS_MESSAGE = "组织、用户名或密码不正确"


def add_identity_probe(app: FastAPI) -> None:
    @app.get("/api/v1/test/identity")
    def identity_probe(
        request: Request,
        identity: Annotated[str, Depends(require_identity_allow_pending)],
    ) -> Any:
        # A minimal service config: its identity_id property must follow the
        # ContextVar set by the dependency.
        cfg = AutomationConfig(default_identity_id="local-dev", template_root=None)
        return success(
            request,
            {"identity_id": identity, "config_identity_id": cfg.identity_id},
        )


@pytest.fixture
def auth_db(monkeypatch, tmp_path) -> Generator[Any, None, None]:
    """A temporary SQLite file, never the configured dev database."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'auth_test.db'}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    test_session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", test_session)
    yield engine
    engine.dispose()


@pytest.fixture
def auth_client(
    auth_db, auth_disabled_by_default, monkeypatch
) -> Generator[TestClient, None, None]:
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_cookie_secure", False)
    monkeypatch.setattr(settings, "auth_session_ttl_seconds", 3600)
    monkeypatch.setattr(settings, "auth_bootstrap_username", "admin")
    monkeypatch.setattr(settings, "auth_bootstrap_password", "")
    app = create_app(chat_enabled=False)
    add_identity_probe(app)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def legacy_auth_client(
    auth_db, auth_disabled_by_default, monkeypatch
) -> Generator[TestClient, None, None]:
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_cookie_secure", False)
    monkeypatch.setattr(settings, "auth_session_ttl_seconds", 3600)
    monkeypatch.setattr(settings, "auth_bootstrap_username", "admin")
    monkeypatch.setattr(settings, "auth_bootstrap_password", "bootstrap-secret-123")
    app = create_app(chat_enabled=False)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def client(auth_client: TestClient) -> Generator[TestClient, None, None]:
    """Shadow conftest's client: auth tests must never use the dev database."""
    yield auth_client


@pytest.fixture
def auth_business_client(
    auth_db, auth_disabled_by_default, monkeypatch
) -> Generator[TestClient, None, None]:
    """A full app with business routers, but no ChatService startup."""
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_cookie_secure", False)
    monkeypatch.setattr(settings, "auth_session_ttl_seconds", 3600)
    monkeypatch.setattr(settings, "auth_bootstrap_password", "")
    app = create_app(chat_enabled=True)

    @asynccontextmanager
    async def auth_only_lifespan(_app: FastAPI) -> Generator[None, None, None]:
        await run_in_threadpool(auth_service.bootstrap_legacy_identity)
        yield

    app.router.lifespan_context = auth_only_lifespan
    # Router-level auth dependency runs before the handler; this stub only
    # answers the request after the forced-password-change gate has passed.
    app.state.chat = SimpleNamespace(list_sessions=lambda *_args, **_kwargs: [])
    with TestClient(app) as client:
        yield client


def register(client: TestClient, slug: str, name: str = "示例组织") -> dict[str, Any]:
    response = client.post(
        f"{AUTH}/register",
        json={"organization_name": name, "organization_slug": slug},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def login(
    client: TestClient, slug: str, password: str, *, username: str | None = None
) -> Any:
    return client.post(
        f"{AUTH}/login",
        json={
            "organization_slug": slug,
            "username": username or slug,
            "password": password,
        },
        headers=CSRF_HEADERS,
    )


def change_password(
    client: TestClient, current: str, new: str, confirm: str | None = None
) -> Any:
    return client.post(
        f"{AUTH}/change-password",
        json={
            "current_password": current,
            "new_password": new,
            "confirm_password": new if confirm is None else confirm,
        },
        headers=CSRF_HEADERS,
    )


def test_register_validation(client: TestClient) -> None:
    invalid = [
        {"organization_name": "a", "organization_slug": "valid-slug"},
        {"organization_name": "  ", "organization_slug": "valid-slug"},
        {"organization_name": "Valid Name", "organization_slug": "ab"},
        {"organization_name": "Valid Name", "organization_slug": "-abc"},
        {"organization_name": "Valid Name", "organization_slug": "abc-"},
        {"organization_name": "Valid Name", "organization_slug": "ABC"},
        {"organization_name": "Valid Name", "organization_slug": "a_b"},
    ]
    for payload in invalid:
        response = client.post(f"{AUTH}/register", json=payload)
        assert response.status_code == 422, response.text
        body = response.json()
        assert body["code"] == "VALIDATION_ERROR"
        assert body["request_id"] == response.headers["X-Request-ID"]


def test_register_creates_organization_and_admin(client: TestClient) -> None:
    data = register(client, "demo-org", "Demo Org")
    assert data["organization_slug"] == "demo-org"
    assert data["organization_name"] == "Demo Org"
    assert data["username"] == "demo-org"
    assert len(data["temporary_password"]) >= 12

    with db_session.SessionLocal() as db:
        org = db.scalar(select(Organization).where(Organization.slug == "demo-org"))
        assert org is not None
        assert org.identity_id == "demo-org"
        user = db.scalar(select(User).where(User.organization_id == org.id))
        assert user is not None
        assert user.username == "demo-org"
        assert user.is_admin is True
        assert user.must_change_password is True
        assert user.password_hash != data["temporary_password"]
        assert verify_password(data["temporary_password"], user.password_hash)


def test_duplicate_slug_is_generic(client: TestClient) -> None:
    register(client, "demo-org")
    response = client.post(
        f"{AUTH}/register",
        json={"organization_name": "Other Org", "organization_slug": "demo-org"},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "ORGANIZATION_EXISTS"
    assert "demo-org" not in body["message"]


def test_login_failures_are_indistinguishable(client: TestClient) -> None:
    registered = register(client, "secure-org")
    attempts = [
        {
            "organization_slug": "missing-org",
            "username": "secure-org",
            "password": registered["temporary_password"],
        },
        {
            "organization_slug": "secure-org",
            "username": "nobody",
            "password": registered["temporary_password"],
        },
        {
            "organization_slug": "secure-org",
            "username": "secure-org",
            "password": "wrong-password",
        },
    ]
    bodies = []
    for payload in attempts:
        response = client.post(f"{AUTH}/login", json=payload, headers=CSRF_HEADERS)
        assert response.status_code == 401
        body = response.json()
        assert body["code"] == "AUTH_INVALID_CREDENTIALS"
        assert body["message"] == INVALID_CREDENTIALS_MESSAGE
        bodies.append(body)
    assert len({body["message"] for body in bodies}) == 1


def test_login_cookie_me_and_logout(client: TestClient) -> None:
    registered = register(client, "cookie-org", "Cookie Org")
    response = login(client, "cookie-org", registered["temporary_password"])
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["organization_slug"] == "cookie-org"
    assert data["identity_id"] == "cookie-org"
    assert data["is_admin"] is True
    assert data["must_change_password"] is True

    cookie_header = response.headers["set-cookie"].lower()
    assert "sa_session=" in cookie_header
    assert "httponly" in cookie_header
    assert "samesite=strict" in cookie_header
    assert "path=/" in cookie_header
    assert "max-age=3600" in cookie_header
    assert "secure" not in cookie_header

    token = response.cookies.get(SESSION_COOKIE_NAME)
    assert token
    with db_session.SessionLocal() as db:
        stored = db.scalars(select(AuthSession.token_hash)).all()
        assert stored == [hash_session_token(token)]
        assert token not in stored[0]

    me = client.get(f"{AUTH}/me")
    assert me.status_code == 200
    assert me.json()["data"] == data

    logout = client.post(f"{AUTH}/logout", headers=CSRF_HEADERS)
    assert logout.status_code == 200
    assert logout.json()["data"] == {}
    assert client.get(f"{AUTH}/me").status_code == 401
    assert client.get(f"{AUTH}/me").json()["code"] == "AUTH_REQUIRED"


def test_invalid_session_cookie_is_rejected(client: TestClient) -> None:
    registered = register(client, "stale-org")
    assert login(client, "stale-org", registered["temporary_password"]).status_code == 200
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, "not-a-real-session")
    response = client.get(f"{AUTH}/me")
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH_REQUIRED"


def test_csrf_header_required_with_session_cookie(client: TestClient) -> None:
    registered = register(client, "csrf-org")
    assert login(client, "csrf-org", registered["temporary_password"]).status_code == 200
    response = client.post(f"{AUTH}/logout")
    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_REJECTED"
    assert client.post(f"{AUTH}/logout", headers=CSRF_HEADERS).status_code == 200


def test_identity_is_scoped_per_organization(auth_client: TestClient) -> None:
    identities = []
    for slug in ("alpha-org", "beta-org"):
        registered = register(auth_client, slug)
        login_response = login(auth_client, slug, registered["temporary_password"])
        assert login_response.status_code == 200
        token = login_response.cookies.get(SESSION_COOKIE_NAME)
        auth_client.cookies.set(SESSION_COOKIE_NAME, token)
        response = auth_client.get("/api/v1/test/identity")
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["identity_id"] == slug
        assert data["config_identity_id"] == slug
        identities.append(data["identity_id"])
    assert identities[0] != identities[1]


def test_password_change_unlocks_business_api(
    auth_business_client: TestClient,
) -> None:
    registered = register(auth_business_client, "first-login-org")
    login_response = login(
        auth_business_client, "first-login-org", registered["temporary_password"]
    )
    assert login_response.status_code == 200
    assert login_response.json()["data"]["must_change_password"] is True

    blocked = auth_business_client.get("/api/v1/chat/sessions")
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "PASSWORD_CHANGE_REQUIRED"
    assert blocked.json()["message"] == "请先修改初始密码再继续"
    # /me stays reachable so the client can finish the flow.
    assert auth_business_client.get(f"{AUTH}/me").status_code == 200

    bad_current = change_password(
        auth_business_client,
        "wrong-password",
        "new-pass-123",
    )
    assert bad_current.status_code == 401
    assert bad_current.json()["code"] == "AUTH_INVALID_CURRENT_PASSWORD"

    mismatch = change_password(
        auth_business_client,
        registered["temporary_password"],
        "new-pass-123",
        "different-123",
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["code"] == "PASSWORD_MISMATCH"

    too_short = change_password(
        auth_business_client, registered["temporary_password"], "short"
    )
    assert too_short.status_code == 422
    assert too_short.json()["code"] == "VALIDATION_ERROR"

    success = change_password(
        auth_business_client, registered["temporary_password"], "new-pass-123"
    )
    assert success.status_code == 200, success.text
    assert success.json()["data"]["must_change_password"] is False
    assert auth_business_client.get(f"{AUTH}/me").json()["data"]["must_change_password"] is False

    allowed = auth_business_client.get("/api/v1/chat/sessions")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["data"] == {"sessions": []}

    # The new password works; the temporary one no longer does.
    auth_business_client.cookies.clear()
    assert login(
        auth_business_client, "first-login-org", "new-pass-123"
    ).status_code == 200
    auth_business_client.cookies.clear()
    assert login(
        auth_business_client, "first-login-org", registered["temporary_password"]
    ).status_code == 401


def test_change_password_keeps_current_session_only(
    auth_client: TestClient,
) -> None:
    registered = register(auth_client, "session-org")
    first = login(auth_client, "session-org", registered["temporary_password"])
    first_token = first.cookies.get(SESSION_COOKIE_NAME)
    auth_client.cookies.clear()
    second = login(auth_client, "session-org", registered["temporary_password"])
    second_token = second.cookies.get(SESSION_COOKIE_NAME)

    changed = change_password(
        auth_client, registered["temporary_password"], "brand-new-pass"
    )
    assert changed.status_code == 200
    assert auth_client.get(f"{AUTH}/me").status_code == 200

    auth_client.cookies.clear()
    auth_client.cookies.set(SESSION_COOKIE_NAME, first_token)
    stale = auth_client.get(f"{AUTH}/me")
    assert stale.status_code == 401
    assert stale.json()["code"] == "AUTH_REQUIRED"

    auth_client.cookies.clear()
    auth_client.cookies.set(SESSION_COOKIE_NAME, second_token)
    assert auth_client.get(f"{AUTH}/me").status_code == 200


def test_bootstrap_keeps_legacy_identity_with_configured_admin(
    legacy_auth_client: TestClient,
) -> None:
    with db_session.SessionLocal() as db:
        org = db.scalar(select(Organization).where(Organization.slug == "local-dev"))
        assert org is not None
        assert org.identity_id == "local-dev"
        admin = db.scalar(select(User).where(User.organization_id == org.id))
        assert admin is not None
        assert admin.username == "admin"
        assert admin.must_change_password is True
        assert admin.password_hash != "bootstrap-secret-123"

    response = login(
        legacy_auth_client,
        "local-dev",
        "bootstrap-secret-123",
        username="admin",
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["identity_id"] == "local-dev"
    assert data["is_admin"] is True


def test_business_resources_are_isolated_between_organizations(
    chat_env: TestClient, monkeypatch
) -> None:
    """Two real sessions must not see or touch each other's business data."""
    monkeypatch.setattr(settings, "auth_enabled", True)
    client = chat_env
    client.headers.update(CSRF_HEADERS)
    slugs = ("isolation-a", "isolation-b")
    tokens: dict[str, str] = {}

    for slug in slugs:
        registered = register(client, slug)
        response = login(client, slug, registered["temporary_password"])
        assert response.status_code == 200, response.text
        token = response.cookies.get(SESSION_COOKIE_NAME)
        assert token
        tokens[slug] = token
        new_password = f"{slug}-new-pass"
        changed = change_password(
            client, registered["temporary_password"], new_password
        )
        assert changed.status_code == 200, changed.text
        client.cookies.clear()

    def call_as(slug: str, method: str, path: str, payload: Any = None) -> Any:
        client.cookies.set(SESSION_COOKIE_NAME, tokens[slug])
        try:
            if payload is None:
                return getattr(client, method)(path, headers=CSRF_HEADERS)
            return getattr(client, method)(
                path, json=payload, headers=CSRF_HEADERS
            )
        finally:
            client.cookies.clear()

    idle_worker(client, 0, monkeypatch)
    idle_worker(client, 1, monkeypatch)

    created_session = call_as(slugs[0], "post", "/api/v1/chat/sessions", {})
    assert created_session.status_code == 201, created_session.text
    session_id = created_session.json()["data"]["session_id"]

    client.cookies.set(SESSION_COOKIE_NAME, tokens[slugs[0]])
    try:
        created_task = new_task(client)
    finally:
        client.cookies.clear()
    assert created_task.status_code == 201, created_task.text
    task_id = created_task.json()["data"]["task_id"]

    created_automation = call_as(
        slugs[0],
        "post",
        "/api/v1/automations",
        {
            "name": "隔离验证自动化",
            "goal": "生成一份隔离验证报告",
            "acceptance_criteria": ["报告可核查"],
            "input_template_id": None,
            "type": "recurring",
            "timezone": "UTC",
            "cron": "0 9 * * *",
        },
    )
    assert created_automation.status_code == 201, created_automation.text
    automation_id = created_automation.json()["data"]["automation_id"]

    for path in (
        f"/api/v1/chat/sessions/{session_id}/messages",
        f"/api/v1/tasks/{task_id}",
        f"/api/v1/automations/{automation_id}",
    ):
        assert call_as(slugs[0], "get", path).status_code == 200

    # In-memory chat state is keyed by session id. A foreign tenant must not be
    # able to probe it or cancel an active turn before the database owner check.
    chat_service = client.app.state.chat
    active_turn = ActiveTurn(session_id, 1, 1)
    active_turn.run_id = "foreign-stop-must-not-touch-this"
    chat_service._turns[session_id] = active_turn
    chat_service._save_failed[session_id] = active_turn.run_id
    try:
        foreign_stop = call_as(
            slugs[1], "post", f"/api/v1/chat/sessions/{session_id}/stop", {}
        )
        assert foreign_stop.status_code == 404, foreign_stop.text
        assert foreign_stop.json()["code"] == "NOT_FOUND"
        assert active_turn.cancel_requested is False

        foreign_send = call_as(
            slugs[1],
            "post",
            f"/api/v1/chat/sessions/{session_id}/messages",
            {"content": "越权消息"},
        )
        assert foreign_send.status_code == 404, foreign_send.text
        assert foreign_send.json()["code"] == "NOT_FOUND"
    finally:
        chat_service._turns.pop(session_id, None)
        chat_service._save_failed.pop(session_id, None)

    denied = [
        ("get", f"/api/v1/chat/sessions/{session_id}/messages", None),
        ("post", f"/api/v1/chat/sessions/{session_id}/messages", {"content": "越权消息"}),
        ("post", f"/api/v1/chat/sessions/{session_id}/stop", {}),
        ("get", f"/api/v1/tasks/{task_id}", None),
        ("get", f"/api/v1/tasks/{task_id}/events", None),
        ("post", f"/api/v1/tasks/{task_id}/cancel", {}),
        ("get", f"/api/v1/automations/{automation_id}", None),
        ("get", f"/api/v1/automations/{automation_id}/runs", None),
        ("post", f"/api/v1/automations/{automation_id}/disable", {}),
    ]
    for method, path, payload in denied:
        response = call_as(slugs[1], method, path, payload)
        assert response.status_code == 404, (
            method,
            path,
            response.status_code,
            response.text,
        )

    for path, key in (
        ("/api/v1/chat/sessions", "sessions"),
        ("/api/v1/tasks", "tasks"),
        ("/api/v1/automations", "automations"),
    ):
        listed = call_as(slugs[1], "get", path)
        assert listed.status_code == 200, listed.text
        assert listed.json()["data"][key] == []
