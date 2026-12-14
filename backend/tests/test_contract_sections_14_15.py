"""End-to-end contract check for sections 14 and 15.

The requests here use the exact payloads the frontend sends
(`frontend/src/api/{auth,agents,projects,cost}.ts`) and assert the keys its
response validators require. It runs the real app with authentication on.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.authz.guard import Principal
from app.cost.service import CostService
from app.core.config import settings
from app.db import models
from app.db import session as db_session
from app.db.base import Base
from app.db.ids import new_id
from app.main import create_app

CSRF = {"X-Requested-With": "SuperAgent"}
PASSWORD = "section-fourteen-password"

RULE_EDITABLE = (
    "default_tier",
    "allowed_tiers",
    "default_chat_candidate_id",
    "allow_user_selection",
    "candidate_ids",
    "strategy",
    "enabled",
)


@pytest.fixture
def env(monkeypatch) -> Any:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_cookie_secure", False)
    monkeypatch.setattr(settings, "auth_session_ttl_seconds", 3600)
    monkeypatch.setattr(settings, "auth_bootstrap_username", "admin")
    monkeypatch.setattr(settings, "auth_bootstrap_password", "")
    monkeypatch.setattr(settings, "chat_identity_id", "default-tenant")
    now = models.utc_now()
    with factory() as db, db.begin():
        db.add(
            models.CliEngine(
                id=new_id(),
                key="mock",
                label="Mock",
                program="mock",
                install_command="",
                version_command="",
                config_home_env="",
                config_dir="",
                headless_template="",
                output_format="json",
                supports_resume=False,
                adapter="mock",
                active=True,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            models.CliInstallation(
                id=new_id(),
                cli_key="mock",
                installed=True,
                version="1.0",
                checked_at=now,
                last_error=None,
            )
        )
    app = create_app(chat_enabled=False)
    yield SimpleNamespace(app=app, Session=factory)
    engine.dispose()


def ok(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == "OK", body
    assert body["request_id"] == response.headers["X-Request-ID"]
    return body["data"]


def post(client: TestClient, path: str, payload: Any = None) -> dict[str, Any]:
    return ok(client.post(path, json={} if payload is None else payload, headers=CSRF))


def sign_in(client: TestClient, slug: str, temporary: str, username: str | None = None) -> dict[str, Any]:
    ok(
        client.post(
            "/api/v1/auth/login",
            json={"organization_slug": slug, "username": username or slug, "password": temporary},
            headers=CSRF,
        )
    )
    return ok(
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": temporary, "new_password": PASSWORD, "confirm_password": PASSWORD},
            headers=CSRF,
        )
    )


def require_keys(item: Any, keys: tuple[str, ...]) -> None:
    for key in keys:
        assert key in item, f"missing {key}: {sorted(item)}"


def test_frontend_payloads_drive_collaboration_and_cost(env: Any) -> None:
    # Session dependencies reset a ContextVar on exit, so each client owns its
    # portal for the whole flow, as the production server does per request.
    with TestClient(env.app) as owner, TestClient(env.app) as member:
        _drive_collaboration_and_cost(env, owner, member)


def _drive_collaboration_and_cost(env: Any, owner: TestClient, member: TestClient) -> None:
    created = ok(
        owner.post(
            "/api/v1/auth/register",
            json={"organization_name": "Acme", "organization_slug": "acme"},
            headers=CSRF,
        )
    )
    admin = sign_in(owner, "acme", created["temporary_password"])
    company_id = admin["company_id"]
    require_keys(
        admin,
        ("user_id", "username", "organization_id", "is_admin", "identity_id", "must_change_password",
         "company_id", "company_role", "display_name", "status", "auth_version", "csrf_token"),
    )
    assert admin["company_role"] == "admin"
    me = ok(owner.get("/api/v1/auth/me"))
    assert "password_hash" not in me and "token" not in me

    # --- users and directory (UsersView) ---
    added = post(owner, "/api/v1/admin/users", {"username": "bob", "display_name": "Bob", "company_role": "member"})
    bob = added["user"]
    require_keys(bob, ("user_id", "username", "version"))
    assert isinstance(ok(owner.get("/api/v1/admin/users"))["users"], list)
    patched = ok(
        owner.patch(
            f"/api/v1/admin/users/{bob['user_id']}",
            json={"expected_version": bob["version"], "display_name": "Bobby"},
            headers=CSRF,
        )
    )["user"]
    assert patched["display_name"] == "Bobby"
    directory = ok(owner.get("/api/v1/directory/users"))["users"]
    assert {item["username"] for item in directory} >= {"acme", "bob"}
    assert all(item["company_id"] == company_id for item in directory)

    bob_identity = sign_in(member, "acme", added["temporary_password"], username="bob")
    assert bob_identity["company_role"] == "member"

    # --- agents and two-step invites (AgentsView) ---
    agent = post(
        owner,
        "/api/v1/agents",
        {
            "name": "研发助手",
            "role_description": "处理获准材料",
            "persona": "只依据共享材料回答",
            "model_mode": "default",
            "skill_ids": [],
            "connectors": [],
        },
    )["agent"]
    require_keys(agent, ("agent_id", "kind", "name", "model_mode", "agent_revision", "created_at", "updated_at"))
    agents = ok(owner.get("/api/v1/agents"))["agents"]
    assert agent["agent_id"] in {item["agent_id"] for item in agents}
    # First login creates exactly one personal SuperAgent, flagged for the UI.
    personal = [item for item in agents if item.get("kind") == "super"]
    assert len(personal) == 1 and personal[0]["owner_user_id"] == admin["user_id"]
    assert personal[0].get("is_personal") is True or personal[0].get("scope") == "personal"
    detail = ok(owner.get(f"/api/v1/agents/{agent['agent_id']}"))
    assert detail["agent"]["agent_id"] == agent["agent_id"]
    assert isinstance(detail.get("sessions", []), list)

    invite = post(owner, f"/api/v1/agents/{agent['agent_id']}/invites", {"user_id": bob["user_id"]})["invite"]
    require_keys(invite, ("invite_id", "agent_id", "status"))
    assert invite["status"] == "pending_owner"
    assert member.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404
    confirmed = post(owner, f"/api/v1/agent-invites/{invite['invite_id']}/confirm", {"request_id": "confirm-1"})
    assert confirmed["invite"]["status"] == "pending_invitee"
    assert member.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404
    accepted = post(member, f"/api/v1/agent-invites/{invite['invite_id']}/accept", {"request_id": "accept-1"})
    assert accepted["invite"]["status"] == "accepted"
    replay = post(member, f"/api/v1/agent-invites/{invite['invite_id']}/accept", {"request_id": "accept-1"})
    assert replay["invite"]["status"] == "accepted"
    joined = ok(member.get(f"/api/v1/agents/{agent['agent_id']}"))["agent"]
    assert joined["my_role"] == "member"
    listing = {item["agent_id"]: item for item in ok(member.get("/api/v1/agents"))["agents"]}
    assert agent["agent_id"] in listing
    rows = ok(owner.get(f"/api/v1/agents/{agent['agent_id']}/members"))["members"]
    assert {row["user_id"] for row in rows} >= {admin["user_id"], bob["user_id"]}
    ok(member.delete(f"/api/v1/agents/{agent['agent_id']}/members/{bob['user_id']}", headers=CSRF))
    assert member.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404

    # --- project (ProjectsView, ProjectDetailView) ---
    project = post(owner, "/api/v1/projects", {"name": "会员权益页", "description": "共同开发"})["project"]
    require_keys(project, ("project_id", "name", "status", "version"))
    assert ok(owner.get("/api/v1/projects"))["projects"][0]["project_id"] == project["project_id"]
    p_invite = post(
        owner,
        f"/api/v1/projects/{project['project_id']}/invites",
        {"user_id": bob["user_id"], "role": "member"},
    )["invite"]
    assert p_invite["status"] == "pending"
    assert member.get(f"/api/v1/projects/{project['project_id']}").status_code == 404
    post(member, f"/api/v1/project-invites/{p_invite['invite_id']}/accept", {"request_id": "join-1"})
    assert ok(member.get(f"/api/v1/projects/{project['project_id']}"))["project"]["my_role"] == "member"

    linked = post(owner, f"/api/v1/projects/{project['project_id']}/agents/{agent['agent_id']}")
    require_keys(linked["agent"], ("agent_id",))
    brief = ok(
        owner.patch(
            f"/api/v1/projects/{project['project_id']}/brief",
            json={"content": "目标与规范"},
            headers=CSRF,
        )
    )["brief"]
    assert brief["content"] == "目标与规范"
    assert ok(member.get(f"/api/v1/projects/{project['project_id']}/brief"))["brief"]["content"] == "目标与规范"
    memory = post(member, f"/api/v1/projects/{project['project_id']}/memory", {"content": "术语表", "title": "术语"})
    require_keys(memory["memory"], ("memory_id", "content"))
    assert ok(member.get(f"/api/v1/projects/{project['project_id']}/memory"))["memory"]
    repo = post(
        owner,
        f"/api/v1/projects/{project['project_id']}/repos",
        {"url": "https://example.invalid/acme/member.git", "name": "member", "provider": "git", "default_branch": "main"},
    )["repo"]
    require_keys(repo, ("repo_id", "url"))
    file = post(
        owner,
        f"/api/v1/projects/{project['project_id']}/files",
        {"path": "docs/brief.md", "title": "简报", "description": "需求", "repo_id": repo["repo_id"]},
    )["file"]
    require_keys(file, ("file_id", "path"))
    assert ok(member.get(f"/api/v1/projects/{project['project_id']}/files"))["files"][0]["file_id"] == file["file_id"]
    task = post(
        member,
        f"/api/v1/projects/{project['project_id']}/tasks",
        {"goal": "实现会员到期说明", "title": "到期说明", "acceptance_criteria": ["页面可见"], "agent_id": agent["agent_id"]},
    )
    require_keys(task, ("task_id",))
    assert ok(member.get(f"/api/v1/projects/{project['project_id']}/tasks"))["tasks"][0]["task_id"] == task["task_id"]
    renamed = ok(
        owner.patch(
            f"/api/v1/projects/{project['project_id']}",
            json={"name": "会员权益页 v2", "expected_version": project["version"]},
            headers=CSRF,
        )
    )["project"]
    assert renamed["name"] == "会员权益页 v2"
    stale = owner.patch(
        f"/api/v1/projects/{project['project_id']}",
        json={"name": "过期版本", "expected_version": project["version"]},
        headers=CSRF,
    )
    assert stale.status_code == 409, stale.text
    assert post(owner, f"/api/v1/projects/{project['project_id']}/archive")["project"]["status"] == "archived"
    assert post(owner, f"/api/v1/projects/{project['project_id']}/reopen")["project"]["status"] == "active"

    # --- cost governance (CostView), admin side ---
    assert member.post("/api/v1/cost/candidates", json={}, headers=CSRF).status_code == 403
    candidate = post(
        owner,
        "/api/v1/cost/candidates",
        {
            "cli_id": "mock",
            "model_id": "mock-general",
            "tier": "standard",
            "task_types": ["chat", "task"],
            "priority": 0,
            "supports_model_pin": True,
            "data_scope": "company",
        },
    )["candidate"]
    require_keys(
        candidate,
        ("candidate_id", "cli_id", "model_id", "enabled", "tier", "task_types", "priority", "supports_model_pin", "data_scope"),
    )
    assert candidate["enabled"] is False
    enabled = post(owner, f"/api/v1/cost/candidates/{candidate['candidate_id']}/enable")["candidate"]
    assert enabled["enabled"] is True
    edited = ok(
        owner.patch(
            f"/api/v1/cost/candidates/{candidate['candidate_id']}",
            json={
                "tier": "standard",
                "priority": 5,
                "supports_model_pin": True,
                "data_scope": "company",
                "task_types": ["chat", "task"],
            },
            headers=CSRF,
        )
    )["candidate"]
    assert edited["priority"] == 5
    assert ok(owner.get("/api/v1/cost/candidates"))["candidates"][0]["candidate_id"] == candidate["candidate_id"]

    price = post(
        owner,
        "/api/v1/cost/prices",
        {
            "candidate_id": candidate["candidate_id"],
            "currency": "CNY",
            "input_price": 1.5,
            "output_price": 3,
            "cache_price": 0.2,
            "unit": "token",
            "effective_at": "2026-12-01",
            "source": "教学价格",
        },
    )["price"]
    require_keys(
        price,
        ("price_id", "candidate_id", "currency", "input_price", "output_price", "cache_price", "unit", "effective_at", "version", "source"),
    )
    prices = ok(owner.get(f"/api/v1/cost/prices?candidate_id={candidate['candidate_id']}"))["prices"]
    assert [item["price_id"] for item in prices] == [price["price_id"]]

    rules = ok(owner.get("/api/v1/cost/rules"))["rules"]
    assert isinstance(rules, list)
    saved = ok(
        owner.patch(
            "/api/v1/cost/rules/chat",
            json={"default_tier": "standard", "allowed_tiers": ["economy", "standard"], "enabled": True},
            headers=CSRF,
        )
    )["rule"]
    require_keys(saved, ("task_type", "default_tier", "allowed_tiers"))
    # The server echoes read-only metadata; only the editable keys may go back.
    editable = {key: saved[key] for key in RULE_EDITABLE if key in saved}
    assert ok(owner.patch("/api/v1/cost/rules/chat", json=editable, headers=CSRF))["rule"]["task_type"] == "chat"
    echoed = owner.patch("/api/v1/cost/rules/task", json=ok(owner.get("/api/v1/cost/rules"))["rules"][0], headers=CSRF)
    assert echoed.status_code == 422, echoed.text

    quota = ok(
        owner.patch(
            f"/api/v1/cost/quotas/{bob['user_id']}",
            json={"unlimited": False, "monthly_limit": 5000},
            headers=CSRF,
        )
    )["quota"]
    require_keys(
        quota,
        ("user_id", "period_start", "period_end", "timezone", "monthly_limit", "unlimited", "settled_tokens", "reserved_tokens", "overage"),
    )
    assert quota["monthly_limit"] == 5000 and quota["unlimited"] is False
    assert isinstance(ok(owner.get("/api/v1/cost/quotas"))["quotas"], list)
    mine = ok(member.get("/api/v1/cost/quotas/me"))["quota"]
    assert mine["user_id"] == bob["user_id"]

    reserved = CostService(env.Session).reserve(
        Principal(company_id=company_id, user_id=bob["user_id"], company_role="member"),
        run_kind="chat",
        platform_run_id="chat-run-1",
        amount=4000,
    )["reservation"]
    rows = ok(owner.get("/api/v1/cost/reservations"))["reservations"]
    require_keys(rows[0], ("reservation_id", "run_kind", "platform_run_id", "user_id", "reserved_tokens", "status", "settled_tokens", "reason"))
    settled = post(
        owner,
        f"/api/v1/cost/reservations/{reserved['reservation_id']}/reconcile",
        {"action": "settle", "reason": "按 Runtime 最终用量补录", "settled_tokens": 1200, "reservation_version": reserved["version"], "request_id": "settle-1"},
    )["reservation"]
    assert settled["status"] == "settled" and settled["settled_tokens"] == 1200

    assert isinstance(ok(member.get("/api/v1/cost/usage?user_id=" + bob["user_id"]))["usage"], list)
    assert isinstance(ok(owner.get("/api/v1/cost/usage"))["usage"], list)
    events = ok(owner.get("/api/v1/cost/audit?action=cost_quota_update"))["events"]
    require_keys(events[0], ("event_id", "actor", "action", "object_type", "object_id", "result", "created_at", "request_id"))
    assert member.get("/api/v1/cost/audit").status_code == 403
