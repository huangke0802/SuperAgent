"""Helpers for real MCP SDK client tests over Streamable HTTP."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, Callable

import httpx2
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db.models import ChatRun, ChatSession, McpRunGrant, TaskDraftRecord, utc_now
from app.mcp.config import McpConfig
from app.mcp.server import build_mcp_app
from app.mcp.storage import GrantContext, TaskDraft, create_draft, issue_grant
from app.runtime.config import runtime_config_from_settings
from app.runtime.registry import build_manager
from app.tasks.config import task_config_from
from app.tasks.service import TaskService

BASE_URL = "http://127.0.0.1:8000"
MCP_URL = f"{BASE_URL}/mcp/"


class _HttpClientTransport:
    """Adapt the SDK's Streamable HTTP client to `mcp.Client`'s Transport API."""

    def __init__(self, url: str, http_client: httpx2.AsyncClient) -> None:
        self.url = url
        self.http_client = http_client
        self._manager = None

    async def __aenter__(self):  # noqa: ANN204
        self._manager = streamable_http_client(self.url, http_client=self.http_client)
        return await self._manager.__aenter__()

    async def __aexit__(self, *args):  # noqa: ANN002, ANN204
        return await self._manager.__aexit__(*args)


async def _client_session(
    app: FastAPI,
    token: str | None,
    action,
    cookie: str | None,
    extra_headers: dict[str, str] | None = None,
):
    transport = httpx2.ASGITransport(app=app)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if cookie:
        headers["Cookie"] = cookie
    if extra_headers:
        headers.update(extra_headers)
    async with httpx2.AsyncClient(
        transport=transport, base_url=BASE_URL, headers=headers
    ) as http_client:
        client = Client(
            _HttpClientTransport(MCP_URL, http_client), raise_exceptions=False
        )
        async with client:
            # Entering the client performs the SDK's initialize handshake.
            assert client.protocol_version
            return await action(client)


async def mcp_call(
    app: FastAPI,
    token: str | None,
    action: Callable[[Client], Any],
    *,
    cookie: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> Any:
    """Run one SDK client session with a Bearer header (never a cookie)."""
    async with app.router.lifespan_context(app):
        return await _client_session(app, token, action, cookie, extra_headers)


async def mcp_calls(app: FastAPI, sessions: list[tuple[str | None, Any]]) -> list[Any]:
    """Several SDK clients sharing one host lifespan (the manager runs once)."""
    async with app.router.lifespan_context(app):
        results = []
        for token, action in sessions:
            try:
                results.append(await _client_session(app, token, action, None))
            except BaseException as exc:  # tests inspect failed handshakes too
                results.append(exc)
        return results


def build_mcp_test_app(engine, monkeypatch, workspace) -> tuple[FastAPI, McpConfig, TaskService, Any]:
    """A minimal host app carrying only the MCP mount and its session lifespan."""
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "runtime_workspace_root", str(workspace))
    runtime = build_manager(runtime_config_from_settings(settings))
    tasks = TaskService(
        task_config_from(settings, runtime.config),
        runtime,
        scan_seconds=3600,
        watchdog_enabled=False,
    )
    cfg = McpConfig(
        grant_ttl_seconds=300,
        draft_ttl_seconds=3600,
        public_url=MCP_URL,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*"],
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*"],
        ),
    )
    from app.mcp.service import McpService

    service = McpService(cfg, tasks)
    server, mcp_app = build_mcp_app(service, cfg)
    app = FastAPI()
    app.state.mcp_test_server = server
    app.mount("/mcp", mcp_app)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with server.session_manager.run():
            yield

    app.router.lifespan_context = lifespan
    return app, cfg, tasks, service


def seed_session(db, identity_id: str = "local-dev", session_id: str = "mcp-session-1") -> str:
    existing = db.get(ChatSession, session_id)
    if existing is not None:
        return session_id
    db.add(
        ChatSession(
            id=session_id,
            identity_id=identity_id,
            agent_id="superagent-default",
            title="mcp",
            workspace_ref="unused",
            status="idle",
            created_at=utc_now(),
            updated_at=utc_now(),
            cli_key="local",
        )
    )
    db.flush()
    return session_id


def seed_run(db, session_id: str, identity_id: str = "local-dev") -> str:
    from app.db.ids import new_id

    run_id = new_id()
    db.add(
        ChatRun(
            id=run_id,
            session_id=session_id,
            user_message_id=new_id(),
            assistant_message_id=new_id(),
            config_snapshot={},
            status="succeeded",
            created_at=utc_now(),
        )
    )
    db.flush()
    return run_id


def seed_grant(
    db,
    *,
    identity_id: str = "local-dev",
    session_id: str = "mcp-session-1",
    allowed_tools: tuple[str, ...] = ("prepare_task", "list_tasks", "get_task"),
    draft_id: str | None = None,
    ttl_seconds: float = 300,
    expired: bool = False,
    revoked: bool = False,
    chat_run_id: str | None = None,
) -> tuple[str, GrantContext]:
    from app.db.ids import new_id

    token, ctx = issue_grant(
        db,
        identity_id=identity_id,
        agent_id="superagent-default",
        session_id=session_id,
        chat_run_id=chat_run_id or new_id(),
        allowed_tools=allowed_tools,
        draft_id=draft_id,
        ttl_seconds=ttl_seconds,
    )
    db.flush()
    if expired:
        db.execute(
            update(McpRunGrant)
            .where(McpRunGrant.id == ctx.id)
            .values(expires_at=utc_now() - timedelta(seconds=1))
        )
    if revoked:
        db.execute(
            update(McpRunGrant)
            .where(McpRunGrant.id == ctx.id)
            .values(revoked_at=utc_now())
        )
    db.flush()
    return token, ctx


def seed_draft(
    db,
    session_id: str = "mcp-session-1",
    identity_id: str = "local-dev",
    chat_run_id: str | None = None,
    *,
    status: str = "confirmed",
    expired: bool = False,
    task_id: str | None = None,
) -> TaskDraftRecord:
    from app.db.ids import new_id

    draft = TaskDraft(
        title="草案标题",
        goal="按草案原文创建任务",
        acceptance_criteria=("结果可验证",),
        source_session_id=session_id,
    )
    row = create_draft(
        db,
        identity_id=identity_id,
        agent_id="superagent-default",
        session_id=session_id,
        source_chat_run_id=chat_run_id or new_id(),
        draft=draft,
        ttl_seconds=3600,
    )
    row.status = status
    row.task_id = task_id
    if expired:
        row.expires_at = utc_now() - timedelta(seconds=5)
    db.flush()
    return row
