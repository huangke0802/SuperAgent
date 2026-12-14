from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.db import session as db_session
from app.db.base import Base
from app.db.models import Agent, AgentMember, Project, Task, User
from app.main import create_app

CSRF = {"X-Requested-With": "SuperAgent"}
PASSWORD = "section-fourteen-password"


@pytest.fixture
def env(monkeypatch) -> Any:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_cookie_secure", False)
    monkeypatch.setattr(settings, "auth_session_ttl_seconds", 3600)
    monkeypatch.setattr(settings, "auth_bootstrap_username", "admin")
    monkeypatch.setattr(settings, "auth_bootstrap_password", "")
    monkeypatch.setattr(settings, "chat_identity_id", "default-tenant")
    app = create_app(chat_enabled=False)
    client = TestClient(app)
    with client:
        yield SimpleNamespace(
            app=app, engine=engine, Session=session_factory, client=client
        )
    engine.dispose()


def data(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == "OK", body
    assert body["request_id"] == response.headers["X-Request-ID"]
    return body["data"]


def register(client: TestClient, slug: str) -> dict[str, Any]:
    return data(
        client.post(
            "/api/v1/auth/register",
            json={"organization_name": f"Company {slug}", "organization_slug": slug},
            headers=CSRF,
        )
    )


def login(client: TestClient, slug: str, password: str, username: str | None = None) -> dict[str, Any]:
    return data(
        client.post(
            "/api/v1/auth/login",
            json={
                "organization_slug": slug,
                "username": username or slug,
                "password": password,
            },
            headers=CSRF,
        )
    )


def change_password(client: TestClient, current: str, new: str = PASSWORD) -> dict[str, Any]:
    return data(
        client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": current,
                "new_password": new,
                "confirm_password": new,
            },
            headers=CSRF,
        )
    )


def company(env: Any, slug: str) -> tuple[TestClient, dict[str, Any], dict[str, Any]]:
    client = env.client
    created = register(client, slug)
    login(client, slug, created["temporary_password"])
    identity = change_password(client, created["temporary_password"])
    return client, created, identity


def add_employee(
    client: TestClient,
    slug: str,
    username: str,
    *,
    role: str = "member",
    request_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "username": username,
        "display_name": username.title(),
        "company_role": role,
    }
    if request_id:
        payload["request_id"] = request_id
    created = data(client.post("/api/v1/admin/users", json=payload, headers=CSRF))
    return {"created": created, "payload": payload}


def employee_client(
    env: Any, slug: str, username: str, temporary_password: str
) -> tuple[TestClient, dict[str, Any]]:
    client = env.client
    identity = login(client, slug, temporary_password, username=username)
    identity = change_password(client, temporary_password)
    return client, identity


def sign_in(client: TestClient, slug: str, username: str | None = None) -> dict[str, Any]:
    return login(client, slug, PASSWORD, username)


def create_agent(client: TestClient, name: str = "协作 Agent") -> dict[str, Any]:
    return data(
        client.post(
            "/api/v1/agents",
            json={
                "name": name,
                "role_description": "协作测试角色",
                "persona": "只处理获准材料",
                "model_mode": "default",
                "skill_ids": [],
                "connectors": [],
            },
            headers=CSRF,
        )
    )["agent"]


def create_project(client: TestClient, name: str = "示例项目") -> dict[str, Any]:
    return data(
        client.post(
            "/api/v1/projects",
            json={"name": name, "description": "协作测试"},
            headers=CSRF,
        )
    )["project"]


def test_auth_summary_tenant_isolation_and_forged_headers(env: Any) -> None:
    client_a, created_a, identity_a = company(env, "company-a")
    client_b, created_b, identity_b = company(env, "company-b")
    sign_in(client_a, "company-a")
    assert identity_a["user_id"] != identity_b["user_id"]
    assert identity_a["company_id"] == created_a["organization_id"]
    assert identity_b["company_id"] == created_b["organization_id"]
    for key in (
        "company_id",
        "company_role",
        "display_name",
        "status",
        "auth_version",
        "csrf_token",
        "user_id",
        "username",
        "organization_id",
        "is_admin",
        "identity_id",
        "must_change_password",
    ):
        assert key in identity_a

    added = add_employee(client_a, "company-a", "shared-name", role="admin")
    assert added["created"]["user"]["user_id"]
    sign_in(client_b, "company-b")
    add_employee(client_b, "company-b", "shared-name")
    sign_in(client_a, "company-a")

    forged = dict(CSRF)
    forged.update(
        {
            "X-Company-Id": identity_b["company_id"],
            "X-User-Id": identity_b["user_id"],
            "X-Company-Role": "admin",
            "X-Owner-User-Id": identity_b["user_id"],
        }
    )
    directory = data(client_a.get("/api/v1/directory/users", headers=forged))
    usernames = [item["username"] for item in directory["users"]]
    assert "shared-name" in usernames
    assert all(item["company_id"] == identity_a["company_id"] for item in directory["users"])

    with env.Session() as db:
        rows = db.scalars(select(User).where(User.username == "shared-name")).all()
        assert len(rows) == 2
        assert {row.company_id for row in rows} == {
            identity_a["company_id"],
            identity_b["company_id"],
        }


def test_admin_versions_request_id_replay_and_last_admin_guard(env: Any) -> None:
    client, _, identity = company(env, "company-admin")
    user_id = identity["user_id"]

    response = client.patch(
        f"/api/v1/admin/users/{user_id}",
        json={"expected_version": 1, "company_role": "member"},
        headers=CSRF,
    )
    assert response.status_code == 409
    assert response.json()["code"] == "LAST_ADMIN"

    created = add_employee(client, "company-admin", "same-request", request_id="create-same-request")
    replay = add_employee(client, "company-admin", "same-request", request_id="create-same-request")
    assert replay["created"]["reused"] is True
    assert replay["created"]["user"]["user_id"] == created["created"]["user"]["user_id"]

    conflict = client.post(
        "/api/v1/admin/users",
        json={
            "request_id": "create-same-request",
            "username": "different-user",
            "display_name": "Different",
        },
        headers=CSRF,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "REQUEST_ID_CONFLICT"


def test_agent_two_step_invite_membership_and_replay(env: Any) -> None:
    client_a, _, identity_a = company(env, "agent-owner")
    employee = add_employee(client_a, "agent-owner", "teammate")
    client_b, identity_b = employee_client(
        env, "agent-owner", "teammate", employee["created"]["temporary_password"]
    )
    sign_in(client_a, "agent-owner")
    agent = create_agent(client_a)

    sign_in(client_b, "agent-owner", "teammate")
    assert client_b.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404
    sign_in(client_a, "agent-owner")
    invite = data(
        client_a.post(
            f"/api/v1/agents/{agent['agent_id']}/invites",
            json={"user_id": identity_b["user_id"]},
            headers=CSRF,
        )
    )["invite"]
    assert invite["status"] == "pending_owner"

    sign_in(client_b, "agent-owner", "teammate")
    early = client_b.post(
        f"/api/v1/agent-invites/{invite['invite_id']}/accept", json={}, headers=CSRF
    )
    assert early.status_code == 409
    assert client_b.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404

    sign_in(client_a, "agent-owner")
    confirmed = data(
        client_a.post(
            f"/api/v1/agent-invites/{invite['invite_id']}/confirm", json={}, headers=CSRF
        )
    )["invite"]
    assert confirmed["status"] == "pending_invitee"
    sign_in(client_b, "agent-owner", "teammate")
    assert client_b.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404

    accepted = data(
        client_b.post(
            f"/api/v1/agent-invites/{invite['invite_id']}/accept", json={}, headers=CSRF
        )
    )
    assert accepted["status"] == "accepted"
    assert data(client_b.get(f"/api/v1/agents/{agent['agent_id']}"))["agent"]["agent_id"] == agent["agent_id"]

    repeated = data(
        client_b.post(
            f"/api/v1/agent-invites/{invite['invite_id']}/accept", json={}, headers=CSRF
        )
    )
    assert repeated["reused"] is True
    with env.Session() as db:
        rows = db.scalars(
            select(AgentMember).where(
                AgentMember.agent_id == agent["agent_id"],
                AgentMember.user_id == identity_b["user_id"],
            )
        ).all()
        assert len(rows) == 1

    sign_in(client_a, "agent-owner")
    removed = data(
        client_a.delete(
            f"/api/v1/agents/{agent['agent_id']}/members/{identity_b['user_id']}",
            headers=CSRF,
        )
    )
    assert removed["status"] == "removed"
    sign_in(client_b, "agent-owner", "teammate")
    replay_after_removal = data(
        client_b.post(
            f"/api/v1/agent-invites/{invite['invite_id']}/accept", json={}, headers=CSRF
        )
    )
    assert replay_after_removal["member"]["status"] == "removed"
    assert client_b.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404


def test_personal_agent_version_conflict_and_private_admin(env: Any) -> None:
    client_a, _, identity_a = company(env, "agent-security")
    employee = add_employee(client_a, "agent-security", "auditor", role="admin")
    client_admin, identity_admin = employee_client(
        env, "agent-security", "auditor", employee["created"]["temporary_password"]
    )
    assert identity_admin["company_role"] == "admin"

    sign_in(client_a, "agent-security")
    agent = create_agent(client_a)
    listed = data(client_a.get("/api/v1/agents"))
    personal_id = listed["personal_agent_id"]
    assert personal_id != agent["agent_id"]
    personal = next(item for item in listed["agents"] if item["agent_id"] == personal_id)
    assert personal["is_personal"] is True

    invite = client_a.post(
        f"/api/v1/agents/{personal_id}/invites",
        json={"user_id": identity_admin["user_id"]},
        headers=CSRF,
    )
    assert invite.status_code == 409
    assert invite.json()["code"] == "PERSONAL_AGENT"

    conflict = client_a.put(
        f"/api/v1/agents/{agent['agent_id']}",
        json={"expected_version": 99, "name": "不会生效"},
        headers=CSRF,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "VERSION_CONFLICT"

    # Company admin manages accounts but does not become the resource owner.
    sign_in(client_admin, "agent-security", "auditor")
    assert client_admin.get(f"/api/v1/agents/{agent['agent_id']}").status_code == 404
    assert data(client_admin.get("/api/v1/admin/users"))["users"]


def test_project_invite_tasks_context_and_archive(env: Any) -> None:
    client_a, _, identity_a = company(env, "project-owner")
    employee = add_employee(client_a, "project-owner", "project-member")
    client_b, identity_b = employee_client(
        env, "project-owner", "project-member", employee["created"]["temporary_password"]
    )
    client_other, _, identity_other = company(env, "project-other")

    sign_in(client_a, "project-owner")
    project = create_project(client_a)
    assert project["status"] == "active"
    assert project["lead_user_id"] == identity_a["user_id"]
    assert project["lead_agent_id"]
    assert any(item["role"] == "lead" for item in project["members"])
    assert any(item["agent_id"] == project["lead_agent_id"] for item in project["agents"])

    sign_in(client_b, "project-owner", "project-member")
    assert client_b.get(f"/api/v1/projects/{project['project_id']}").status_code == 404
    sign_in(client_a, "project-owner")
    cross = client_a.post(
        f"/api/v1/projects/{project['project_id']}/invites",
        json={"user_id": identity_other["user_id"]},
        headers=CSRF,
    )
    assert cross.status_code == 422

    invite = data(
        client_a.post(
            f"/api/v1/projects/{project['project_id']}/invites",
            json={"user_id": identity_b["user_id"], "role": "member"},
            headers=CSRF,
        )
    )["invite"]
    assert invite["status"] == "pending"
    sign_in(client_b, "project-owner", "project-member")
    assert client_b.get(f"/api/v1/projects/{project['project_id']}").status_code == 404
    assert data(
        client_b.post(
            f"/api/v1/project-invites/{invite['invite_id']}/accept", json={}, headers=CSRF
        )
    )["member"]["status"] == "active"
    joined = data(client_b.get(f"/api/v1/projects/{project['project_id']}"))["project"]
    assert joined["my_role"] == "member"
    assert any(item["user_id"] == identity_b["user_id"] for item in joined["members"])

    forbidden_invite = client_b.post(
        f"/api/v1/projects/{project['project_id']}/invites",
        json={"user_id": identity_b["user_id"]},
        headers=CSRF,
    )
    assert forbidden_invite.status_code == 403

    brief = data(
        client_b.patch(
            f"/api/v1/projects/{project['project_id']}/brief",
            json={"content": "共同上下文"},
            headers=CSRF,
        )
    )["brief"]
    assert brief["content"] == "共同上下文"
    sign_in(client_a, "project-owner")
    assert data(client_a.get(f"/api/v1/projects/{project['project_id']}/brief"))["brief"]["content"] == "共同上下文"

    sign_in(client_b, "project-owner", "project-member")
    task = data(
        client_b.post(
            f"/api/v1/projects/{project['project_id']}/tasks",
            json={"goal": "完成项目任务", "title": "项目任务"},
            headers=CSRF,
        )
    )
    assert task["project_id"] == project["project_id"]
    assert task["actor_id"] == identity_b["user_id"]
    tasks = data(client_b.get(f"/api/v1/projects/{project['project_id']}/tasks"))["tasks"]
    assert any(item["task_id"] == task["task_id"] for item in tasks)
    with env.Session() as db:
        row = db.get(Task, task["task_id"])
        assert row.company_id == identity_a["company_id"]
        assert row.actor_id == identity_b["user_id"]
        assert row.project_id == project["project_id"]
        assert row.workspace_ref

    sign_in(client_a, "project-owner")
    archived = data(
        client_a.post(
            f"/api/v1/projects/{project['project_id']}/archive", json={}, headers=CSRF
        )
    )["project"]
    assert archived["status"] == "archived"
    sign_in(client_b, "project-owner", "project-member")
    blocked = client_b.post(
        f"/api/v1/projects/{project['project_id']}/tasks",
        json={"goal": "归档后不应写入"},
        headers=CSRF,
    )
    assert blocked.status_code == 409
    sign_in(client_a, "project-owner")
    assert data(
        client_a.post(
            f"/api/v1/projects/{project['project_id']}/reopen", json={}, headers=CSRF
        )
    )["project"]["status"] == "active"


def test_project_single_lead_and_personal_agent_exclusion(env: Any) -> None:
    client_a, _, identity_a = company(env, "project-lead")
    employee = add_employee(client_a, "project-lead", "candidate")
    client_b, identity_b = employee_client(
        env, "project-lead", "candidate", employee["created"]["temporary_password"]
    )
    sign_in(client_a, "project-lead")
    first = create_project(client_a, "项目一")
    second = create_project(client_a, "项目二")
    assert first["lead_agent_id"] != second["lead_agent_id"]

    sign_in(client_b, "project-lead", "candidate")
    listed = data(client_b.get("/api/v1/agents"))
    personal_id = listed["personal_agent_id"]
    sign_in(client_a, "project-lead")
    attach = client_a.post(
        f"/api/v1/projects/{first['project_id']}/agents/{personal_id}", json={}, headers=CSRF
    )
    assert attach.status_code == 409
    assert attach.json()["code"] == "PERSONAL_AGENT"

    invalid_lead = client_a.patch(
        f"/api/v1/projects/{first['project_id']}",
        json={"expected_version": 1, "lead_user_id": identity_b["user_id"]},
        headers=CSRF,
    )
    assert invalid_lead.status_code == 422
    with env.Session() as db:
        row = db.get(Project, first["project_id"])
        assert row.lead_agent_id == first["lead_agent_id"]
        lead = db.get(Agent, row.lead_agent_id)
        assert lead.kind == "standard"
        assert lead.owner_user_id == identity_a["user_id"]

    lead_detach = client_a.delete(
        f"/api/v1/projects/{first['project_id']}/agents/{first['lead_agent_id']}",
        headers=CSRF,
    )
    assert lead_detach.status_code == 409
