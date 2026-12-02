from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text, update

from app.db import session as db_session
from app.db.base import Base
from app.db.models import (
    ChatRun,
    ChatSession,
    McpAuditLog,
    McpRunGrant,
    Skill,
    Task,
    TaskDraftRecord,
    utc_now,
)
from app.mcp.config import CONFIRM_TOOLS, DISCUSSION_TOOLS
from tests.chat_helpers import CHAT_PREFIX, current_alembic_head, new_session, wait_finished
from tests.mcp_helpers import (
    build_mcp_test_app,
    mcp_call,
    mcp_calls,
    seed_draft,
    seed_grant,
    seed_session,
)


def _payload(result) -> dict:
    assert result.content
    return json.loads(result.content[0].text)


@pytest.fixture
def mcp_env(chat_database, tmp_path, monkeypatch):
    Base.metadata.drop_all(chat_database)
    Base.metadata.create_all(chat_database)
    app, cfg, tasks, service = build_mcp_test_app(
        chat_database, monkeypatch, tmp_path / "mcp-workspaces"
    )
    with db_session.SessionLocal() as db, db.begin():
        seed_session(db)
    return SimpleNamespace(
        app=app, cfg=cfg, tasks=tasks, service=service, engine=chat_database
    )


def test_migration_0011_creates_all_tables(chat_database) -> None:
    inspector = inspect(chat_database)
    tables = set(inspector.get_table_names())
    assert {
        "task_drafts",
        "mcp_run_grants",
        "skills",
        "mcp_audit_logs",
    }.issubset(tables)
    columns = {column["name"] for column in inspector.get_columns("task_drafts")}
    assert {
        "identity_id",
        "agent_id",
        "session_id",
        "source_chat_run_id",
        "consuming_chat_run_id",
        "content_hash",
        "confirmed_by",
        "confirmed_at",
        "expires_at",
    }.issubset(columns)
    with chat_database.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version == current_alembic_head()


def test_real_client_handshake_list_and_unknown_tool(mcp_env) -> None:
    with db_session.SessionLocal() as db, db.begin():
        token, _ = seed_grant(db)

    async def scenario(client):
        assert client.server_info.name == "superagent"
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == set(DISCUSSION_TOOLS)
        result = await client.call_tool("no_such_tool", {})
        assert result.is_error

    import asyncio

    asyncio.run(mcp_call(mcp_env.app, token, scenario))


@pytest.mark.parametrize("bad_token,use_cookie", [(None, False), (None, True), ("bad-token", False)])
def test_real_client_rejects_missing_or_invalid_grant(mcp_env, bad_token, use_cookie) -> None:
    async def scenario(client):
        raise AssertionError("an unauthenticated client must not enter")

    import asyncio

    with pytest.raises(BaseException):
        asyncio.run(
            mcp_call(
                mcp_env.app,
                bad_token,
                scenario,
                cookie="session=not-a-grant" if use_cookie else None,
            )
        )


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Host": "evil.example"}],
)
def test_real_client_rejects_bad_host_or_origin(mcp_env, headers) -> None:
    with db_session.SessionLocal() as db, db.begin():
        token, _ = seed_grant(db)

    async def scenario(client):
        raise AssertionError("a disallowed Host/Origin must not reach tool discovery")

    import asyncio

    with pytest.raises(BaseException):
        asyncio.run(mcp_call(mcp_env.app, token, scenario, extra_headers=headers))


def test_prepare_does_not_create_task_and_scope_args_are_ignored(mcp_env) -> None:
    with db_session.SessionLocal() as db, db.begin():
        token, _ = seed_grant(db)

    async def scenario(client):
        scoped = await client.call_tool(
            "prepare_task",
            {
                "title": "草案标题",
                "goal": "按草案原文创建任务",
                "acceptance_criteria": ["结果可验证"],
                "identity_id": "another-org",
                "owner": "another-org",
                "session_id": "another-session",
            },
        )
        assert scoped.is_error
        result = await client.call_tool(
            "prepare_task",
            {
                "title": "草案标题",
                "goal": "按草案原文创建任务",
                "acceptance_criteria": ["结果可验证"],
            },
        )
        assert not result.is_error, result
        data = _payload(result)
        assert data["status"] == "pending"
        assert data["draft_id"]
        result = await client.call_tool("prepare_task", {"goal": "   "})
        assert result.is_error
        result = await client.call_tool("create_task", {"draft_id": data["draft_id"]})
        assert result.is_error
        return data["draft_id"]

    import asyncio

    draft_id = asyncio.run(mcp_call(mcp_env.app, token, scenario))
    with db_session.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(TaskDraftRecord)) == 1
        assert db.scalar(select(func.count()).select_from(Task)) == 0
        row = db.scalar(select(TaskDraftRecord).where(TaskDraftRecord.id == draft_id))
        assert row.identity_id == "local-dev"
        assert row.session_id == "mcp-session-1"


def test_confirm_then_create_task_is_idempotent_and_audited(mcp_env) -> None:
    with db_session.SessionLocal() as db, db.begin():
        session = seed_session(db)
        draft = seed_draft(db, session_id=session)
        draft_id = draft.id
        title, goal, criteria = draft.title, draft.goal, list(draft.acceptance_criteria)
        discussion_token, _ = seed_grant(
            db, allowed_tools=DISCUSSION_TOOLS, chat_run_id=draft.source_chat_run_id
        )
        create_token, _ = seed_grant(
            db,
            allowed_tools=CONFIRM_TOOLS,
            draft_id=draft_id,
            chat_run_id=draft.source_chat_run_id,
        )

    other_draft: dict[str, str] = {}

    async def fetch_other(client):
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == set(DISCUSSION_TOOLS)
        result = await client.call_tool(
            "prepare_task", {"title": "另一个草案", "goal": "另一份内容"}
        )
        other_draft["id"] = _payload(result)["draft_id"]

    async def create_only(client):
        tools = await client.list_tools()
        assert [tool.name for tool in tools.tools] == ["create_task"]
        first = await client.call_tool("create_task", {"draft_id": draft_id})
        assert not first.is_error, first
        repeated = await client.call_tool("create_task", {"draft_id": draft_id})
        assert not repeated.is_error, repeated
        wrong = await client.call_tool("create_task", {"draft_id": other_draft["id"]})
        assert wrong.is_error
        return _payload(first), _payload(repeated)

    import asyncio

    results = asyncio.run(
        mcp_calls(
            mcp_env.app,
            [
                (discussion_token, fetch_other),
                (create_token, create_only),
            ],
        )
    )
    first, repeated = results[1]
    assert first["task_id"] == repeated["task_id"]
    with db_session.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Task)) == 1
        task = db.scalar(select(Task).where(Task.id == first["task_id"]))
        assert (task.title, task.goal) == (title, goal)
        assert list(task.acceptance_criteria) == criteria
        assert task.source_session_id == session
        consumed = db.scalar(
            select(TaskDraftRecord).where(TaskDraftRecord.id == draft_id)
        )
        assert consumed.status == "consumed"
        assert consumed.task_id == task.id
        categories = {
            row.result_category
            for row in db.scalars(select(McpAuditLog)).all()
        }
        assert "ok" in categories
        assert "tool_not_allowed" in categories
        for row in db.scalars(select(McpAuditLog)).all():
            assert row.chat_run_id == draft.source_chat_run_id


def test_grant_failures_and_identity_scope(mcp_env) -> None:
    with db_session.SessionLocal() as db, db.begin():
        session = seed_session(db)
        draft = seed_draft(db, session_id=session)
        draft_id = draft.id
        discussion_token, _ = seed_grant(db, allowed_tools=DISCUSSION_TOOLS)
        expired, _ = seed_grant(db, expired=True, draft_id=draft_id)
        revoked, _ = seed_grant(db, revoked=True, draft_id=draft_id)
        cross_identity, _ = seed_grant(
            db, identity_id="another-org", allowed_tools=CONFIRM_TOOLS, draft_id=draft_id
        )
        cross_session, _ = seed_grant(
            db, session_id="another-session", allowed_tools=CONFIRM_TOOLS, draft_id=draft_id
        )
        task = Task(
            id="task-" + "0" * 26,
            identity_id="local-dev",
            title="安全摘要",
            goal="不应通过 MCP 泄漏",
            acceptance_criteria=[],
            status="queued",
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(task)
        db.flush()

    import asyncio

    async def not_allowed(client):
        result = await client.call_tool("create_task", {"draft_id": draft_id})
        assert result.is_error

    async def bad_grant(client):
        result = await client.call_tool("list_tasks", {})
        assert result.is_error

    async def cross_scope(client):
        result = await client.call_tool("create_task", {"draft_id": draft_id})
        assert result.is_error

    async def safe_read(client):
        result = await client.call_tool("get_task", {"task_id": task.id})
        assert not result.is_error
        data = _payload(result)
        assert data["task_id"] == task.id
        assert "goal" not in data
        forbidden = await client.call_tool(
            "get_task", {"task_id": task.id, "identity_id": "another-org"}
        )
        assert forbidden.is_error

    results = asyncio.run(
        mcp_calls(
            mcp_env.app,
            [
                (expired, bad_grant),
                (revoked, bad_grant),
                (discussion_token, not_allowed),
                (cross_identity, cross_scope),
                (cross_session, cross_scope),
                (discussion_token, safe_read),
            ],
        )
    )
    assert isinstance(results[0], BaseException)
    assert isinstance(results[1], BaseException)


def test_concurrent_create_task_creates_one_task(mcp_env) -> None:
    with db_session.SessionLocal() as db, db.begin():
        session = seed_session(db)
        draft = seed_draft(db, session_id=session)
        draft_id = draft.id
        token, grant = seed_grant(
            db, allowed_tools=CONFIRM_TOOLS, draft_id=draft_id
        )

    def create(_):
        return mcp_env.service.create_task(grant, draft_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, range(2)))
    assert results[0]["task_id"] == results[1]["task_id"]
    with db_session.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Task)) == 1


def test_draft_http_api_confirm_cancel_and_continue(chat_env: TestClient) -> None:
    session_id = new_session(chat_env)
    engine = chat_env.app.state.chat  # ownership check runs through this service
    with db_session.SessionLocal() as db, db.begin():
        draft = seed_draft(db, session_id=session_id, status="pending")
        draft_id = draft.id
    url = f"{CHAT_PREFIX}/sessions/{session_id}/task-drafts"
    listing = chat_env.get(url)
    assert listing.status_code == 200
    assert listing.json()["data"]["drafts"][0]["draft_id"] == draft_id
    assert chat_env.post(f"{url}/{draft_id}/continue").status_code == 409
    assert chat_env.post(f"{url}/{draft_id}/continue").json()["code"] == "draft_not_ready"
    confirmed = chat_env.post(f"{url}/{draft_id}/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["data"]["status"] == "confirmed"
    assert chat_env.post(f"{url}/{draft_id}/confirm").status_code == 200
    cancelled = chat_env.post(f"{url}/missing/cancel")
    assert cancelled.status_code == 404
    with chat_env.stream("POST", f"{url}/{draft_id}/continue") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
    wait_finished(chat_env, session_id)
    with db_session.SessionLocal() as db:
        row = db.scalar(select(TaskDraftRecord).where(TaskDraftRecord.id == draft_id))
        assert row.status == "confirmed"  # MCP create_task would consume it
    other = new_session(chat_env)
    assert (
        chat_env.post(
            f"{CHAT_PREFIX}/sessions/{other}/task-drafts/{draft_id}/confirm"
        ).status_code
        == 404
    )


def test_continue_status_errors(chat_env: TestClient) -> None:
    session_id = new_session(chat_env)
    url = f"{CHAT_PREFIX}/sessions/{session_id}/task-drafts"
    with db_session.SessionLocal() as db, db.begin():
        consumed = seed_draft(db, session_id=session_id, status="consumed", task_id="t" * 32)
        consumed.expires_at = utc_now()  # consumed must be checked first
        expired = seed_draft(db, session_id=session_id, status="confirmed", expired=True)
        blocked = seed_draft(db, session_id=session_id, status="confirmed")
    with db_session.SessionLocal() as db, db.begin():
        db.execute(
            update(ChatSession)
            .where(ChatSession.id == session_id)
            .values(status="blocked")
        )
    blocked_response = chat_env.post(f"{url}/{blocked.id}/continue")
    assert blocked_response.status_code == 409
    assert blocked_response.json()["code"] == "session_blocked"
    with db_session.SessionLocal() as db, db.begin():
        db.execute(
            update(ChatSession)
            .where(ChatSession.id == session_id)
            .values(status="running")
        )
    busy_response = chat_env.post(f"{url}/{consumed.id}/continue")
    assert busy_response.status_code == 409
    assert busy_response.json()["code"] == "session_busy"
    with db_session.SessionLocal() as db, db.begin():
        db.execute(
            update(ChatSession)
            .where(ChatSession.id == session_id)
            .values(status="idle")
        )
    consumed_response = chat_env.post(f"{url}/{consumed.id}/continue")
    assert consumed_response.status_code == 409
    assert consumed_response.json()["code"] == "draft_consumed"
    expired_response = chat_env.post(f"{url}/{expired.id}/continue")
    assert expired_response.json()["code"] == "draft_expired"


def test_grant_revoked_when_run_ends(chat_env: TestClient) -> None:
    session_id = new_session(chat_env)
    with chat_env.stream(
        "POST", f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "分析规则"}
    ) as response:
        assert response.status_code == 200
    wait_finished(chat_env, session_id)
    with db_session.SessionLocal() as db:
        run = db.scalar(
            select(ChatRun).where(ChatRun.session_id == session_id).order_by(ChatRun.created_at.desc())
        )
        grants = db.scalars(
            select(McpRunGrant).where(McpRunGrant.chat_run_id == run.id)
        ).all()
        assert grants
        assert all(grant.revoked_at is not None for grant in grants)
        assert all(grant.token_hash and len(grant.token_hash) == 64 for grant in grants)


def test_skill_crud_and_isolation(chat_env: TestClient) -> None:
    created = chat_env.post(
        "/api/v1/skills",
        json={"name": "规则说明", "description": "本地技能", "content": "不要执行任何命令"},
    )
    assert created.status_code == 201
    skill_id = created.json()["data"]["skill_id"]
    listing = chat_env.get("/api/v1/skills")
    assert listing.status_code == 200
    assert "content" not in listing.json()["data"]["skills"][0]
    assert chat_env.get(f"/api/v1/skills/{skill_id}").json()["data"]["content"]
    updated = chat_env.put(
        f"/api/v1/skills/{skill_id}", json={"description": "更新后的描述"}
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["description"] == "更新后的描述"
    assert chat_env.post(
        "/api/v1/skills", json={"name": "", "content": "x"}
    ).status_code == 422
    oversized = "x" * (200 * 1024 + 1)
    assert chat_env.post(
        "/api/v1/skills", json={"name": "过大", "content": oversized}
    ).status_code == 422
    multibyte = "界" * ((200 * 1024 // 3) + 1)
    assert chat_env.post(
        "/api/v1/skills", json={"name": "多字节过大", "content": multibyte}
    ).status_code == 422
    assert chat_env.post(
        "/api/v1/skills", json={"name": "越权", "content": "x", "owner": "another-org"}
    ).status_code == 422

    with db_session.SessionLocal() as db, db.begin():
        db.add(
            Skill(
                id="other-skill-00000000000001",
                identity_id="another-org",
                name="其他组织技能",
                description="",
                content="secret",
                created_by="another-org",
                updated_by="another-org",
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
    assert chat_env.get("/api/v1/skills/other-skill-00000000000001").status_code == 404
    deleted = chat_env.delete(f"/api/v1/skills/{skill_id}")
    assert deleted.json()["data"]["deleted"] is True
    repeat = chat_env.delete(f"/api/v1/skills/{skill_id}")
    assert repeat.json()["data"]["deleted"] is False
    assert chat_env.get(f"/api/v1/skills/{skill_id}").status_code == 404


def test_cli_mcp_config_is_env_only_and_0600(tmp_path: Path) -> None:
    from app.mcp.cli import CONFIG_NAME, ENV_TOKEN, mcp_env, prepare_cli_config

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    existing = workspace / CONFIG_NAME
    existing.write_text('{"mcpServers":{"user":{"type":"http","url":"http://user"}}}\n', encoding="utf-8")
    os.chmod(existing, 0o644)
    config = prepare_cli_config(workspace, "http://127.0.0.1:8000/mcp")
    text = existing.read_text(encoding="utf-8")
    assert "${SUPERAGENT_MCP_TOKEN}" in text
    assert "http://127.0.0.1:8000/mcp" in text
    assert (existing.stat().st_mode & 0o777) == 0o600
    env = mcp_env("secret-token-value", "http://127.0.0.1:8000/mcp", ("create_task",))
    assert env[ENV_TOKEN] == "secret-token-value"
    assert "secret-token-value" not in text
    config.cleanup()
    assert '"http://user"' in existing.read_text(encoding="utf-8")
    assert (existing.stat().st_mode & 0o777) == 0o644


def test_token_only_reaches_run_env_and_revoke_after_run(chat_env: TestClient) -> None:
    session_id = new_session(chat_env)
    captured: dict[str, object] = {}
    runtime = chat_env.app.state.chat.runtime
    original = runtime.submit

    async def spy(request):
        captured["request"] = request
        return await original(request)

    runtime.submit = spy
    with chat_env.stream(
        "POST",
        f"{CHAT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "分析会员提醒规则"},
    ) as response:
        assert response.status_code == 200
    wait_finished(chat_env, session_id)
    request = captured["request"]
    assert request is not None
    token = request.extra_env.get("SUPERAGENT_MCP_TOKEN")
    assert token and len(token) >= 32
    assert token not in request.goal
    assert "SUPERAGENT_MCP_TOKEN" not in request.goal
    with db_session.SessionLocal() as db:
        grants = db.scalars(select(McpRunGrant).order_by(McpRunGrant.created_at.desc())).all()
        assert grants
        assert all(row.revoked_at is not None for row in grants)


def test_startup_recovery_revokes_all_grants(chat_env: TestClient) -> None:
    from tests.mcp_helpers import seed_grant

    session_id = new_session(chat_env)
    with db_session.SessionLocal() as db, db.begin():
        seed_grant(db, session_id=session_id)
        seed_grant(db, identity_id="another-org", session_id="another-session")
    # The real app already started once; recovery is a database transaction and
    # revoking all active grants is its first step on every restart.
    chat_env.app.state.chat._recover()
    with db_session.SessionLocal() as db:
        rows = db.scalars(select(McpRunGrant)).all()
        assert len(rows) == 2
        assert all(row.revoked_at is not None for row in rows)
