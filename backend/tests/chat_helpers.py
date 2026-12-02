"""Helpers for chat tests.

Chat tests need a real MySQL schema (locking, JSON, MEDIUMTEXT, migrations).
They run against a separate database whose name ends in `_test`, created and
migrated from scratch, and are skipped when that server is not reachable.
The fixtures live in conftest.py; this module holds plain functions.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db.base import Base
from app.main import create_app

BACKEND = Path(__file__).resolve().parents[1]
CHAT_PREFIX = "/api/v1/chat"
TEST_DATABASE = "superagent_chat_test"


def test_database_url() -> str:
    override = os.environ.get("CHAT_TEST_DATABASE_URL")
    if override:
        return override
    # Same server and credentials as the configured dev database, other schema.
    # `str(url)` hides the password; the real one is needed to connect.
    return (
        make_url(settings.database_url())
        .set(database=TEST_DATABASE)
        .render_as_string(hide_password=False)
    )


def _create_test_database_as_root(url) -> bool:
    """One-time setup with the local root password from the environment or `.env`."""
    root_password = os.environ.get("MYSQL_ROOT_PASSWORD")
    if not root_password:
        env_file = settings.model_config["env_file"]
        if os.path.isfile(env_file):
            for line in Path(env_file).read_text(encoding="utf-8").splitlines():
                key, _, value = line.partition("=")
                if key.strip() == "MYSQL_ROOT_PASSWORD":
                    root_password = value.strip()
    if not root_password:
        return False
    root_url = f"{url.drivername}://root:{root_password}@{url.host}:{url.port}/?charset=utf8mb4"
    engine = create_engine(
        root_url, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 3}
    )
    try:
        with engine.connect() as connection:
            connection.execute(text(f"CREATE DATABASE IF NOT EXISTS `{url.database}`"))
            connection.execute(text(f"GRANT ALL ON `{url.database}`.* TO '{url.username}'@'%'"))
        return True
    except Exception:  # noqa: BLE001 - fall back to skipping the suite
        return False
    finally:
        engine.dispose()


def create_chat_database():
    """Create an empty test schema, migrate it from revision 0, and return its engine."""
    url = make_url(test_database_url())
    if not (url.database or "").endswith("_test"):
        raise pytest.UsageError("chat tests refuse to run on a database not ending in _test")
    server_url = (
        f"{url.drivername}://{url.username}:{url.password}@{url.host}:{url.port}/?charset=utf8mb4"
    )
    admin = create_engine(
        server_url, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 3}
    )
    try:
        with admin.connect() as connection:
            connection.execute(text(f"CREATE DATABASE IF NOT EXISTS `{url.database}`"))
    except Exception as exc:  # noqa: BLE001 - report why the suite is skipped
        if not _create_test_database_as_root(url):
            pytest.skip(
                f"MySQL test database cannot be created ({type(exc).__name__}); "
                "it is created automatically when MYSQL_ROOT_PASSWORD is set"
            )
    finally:
        admin.dispose()

    engine = create_engine(url.render_as_string(hide_password=False), pool_pre_ping=True)
    # Start from a truly empty schema, whatever an earlier run left behind.
    Base.metadata.drop_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
    alembic = AlembicConfig(str(BACKEND / "alembic.ini"))
    # env.py reads settings.database_url(): point it at the test schema only for this call.
    with MonkeyPatch.context() as patcher:
        patcher.setattr(settings, "db_name", url.database)
        command.upgrade(alembic, "head")
    return engine


def current_alembic_head() -> str:
    """The revision a freshly created test schema must be migrated to."""
    alembic = AlembicConfig(str(BACKEND / "alembic.ini"))
    return ScriptDirectory.from_config(alembic).get_current_head()


def drop_chat_database(engine) -> None:
    Base.metadata.drop_all(engine)
    engine.dispose()


def build_chat_env(engine, tmp_path, monkeypatch) -> TestClient:
    """A running app on the test database with an isolated workspace root."""
    monkeypatch.setattr(settings, "runtime_workspace_root", str(tmp_path / "ws"))
    monkeypatch.setattr(settings, "chat_default_title", "新对话")
    monkeypatch.setattr(settings, "runtime_mock_scenario", "success")
    monkeypatch.setattr(settings, "runtime_stop_grace_seconds", 0.2)
    monkeypatch.setattr(settings, "runtime_force_grace_seconds", 0.2)
    monkeypatch.setattr(settings, "chat_save_max_attempts", 3)
    monkeypatch.setattr(settings, "chat_sse_queue_events", 256)
    monkeypatch.setattr(settings, "chat_sse_queue_bytes", 1024 * 1024)
    monkeypatch.setattr(settings, "chat_max_reply_bytes", 1024 * 1024)
    # Tasks: short waits so tests do not depend on real time.
    monkeypatch.setattr(settings, "task_schedule_interval_seconds", 0.05)
    monkeypatch.setattr(settings, "task_watchdog_interval_seconds", 0.05)
    monkeypatch.setattr(settings, "task_stop_grace_seconds", 3.0)
    monkeypatch.setattr(settings, "task_startup_deadline_seconds", 5.0)
    monkeypatch.setattr(settings, "task_save_retry_seconds", 0.05)

    # Hard guard: the app under test must be bound to the test schema, never to
    # the configured dev database, before any request is made.
    test_session = sessionmaker(bind=engine, expire_on_commit=False)
    with test_session() as probe:
        bound_name = probe.execute(text("SELECT DATABASE()")).scalar()
    expected = make_url(test_database_url()).database
    if bound_name != expected or not str(bound_name).endswith("_test"):
        raise pytest.UsageError(f"refusing to run chat tests against database {bound_name!r}")
    if settings.db_name == bound_name:
        raise pytest.UsageError("the configured dev database must not be the test database")
    monkeypatch.setattr("app.db.session.SessionLocal", test_session)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return TestClient(create_app())


def service(client: TestClient) -> Any:
    return client.app.state.chat


def engine_of(client: TestClient) -> Any:
    """The engine the running app is bound to (the test schema)."""
    from app.db import session as db_session

    return db_session.SessionLocal.kw["bind"]


def custom_runtime(client: TestClient, plugin_cls=None, **config_changes) -> Any:
    """A Runtime with a custom `local` plugin and/or config changes.

    Like the real service, the Runtime reads its config when it is built; so a
    test first sets `settings` and then calls this.
    """
    from dataclasses import replace

    from app.runtime.registry import build_manager

    current = client.app.state.chat.runtime
    config = replace(current.config, mock_scenario=settings.runtime_mock_scenario)
    if config_changes:
        config = replace(config, **config_changes)
    # One shared plugin instance, reachable as `runtime.test_plugin`.
    plugin = plugin_cls(config) if plugin_cls is not None else None
    runtime = build_manager(
        config,
        environment_factories={"local": (lambda cfg: plugin)} if plugin is not None else None,
    )
    runtime.test_plugin = plugin
    # Chat and tasks share one Runtime: hand it to both, Workers included.
    state = client.app.state
    state.chat.runtime = runtime
    tasks = getattr(state, "tasks", None)
    if tasks is not None:
        tasks.runtime = runtime
        for worker in tasks._workers:
            worker.runtime = runtime
    return runtime  # closed together with the app


def set_limits(client: TestClient, **limits: int) -> None:
    """Change limits of the running service.

    The service reads its limits when it starts, like production; changing
    `settings` afterwards would have no effect.
    """
    from dataclasses import replace

    svc = client.app.state.chat
    fields = {"max_reply_bytes", "save_max_attempts"}
    svc.cfg = replace(svc.cfg, **{key: value for key, value in limits.items() if key in fields})
    if "sse_queue_events" in limits:
        svc._max_events = limits["sse_queue_events"]
    if "sse_queue_bytes" in limits:
        svc._max_bytes = limits["sse_queue_bytes"]


def counting(runtime) -> list[int]:
    """Count `submit` calls on a runtime: returns a one-element list of calls."""
    calls = [0]
    real = runtime.submit

    async def submit(request):
        calls[0] += 1
        return await real(request)

    runtime.submit = submit
    return calls


def until(lines, wanted: str) -> dict[str, Any]:
    """Read SSE lines until an event of `wanted` type arrives; return its payload."""
    for name, payload in parse_sse(lines):
        if name == wanted:
            return payload
    raise AssertionError(f"stream ended before {wanted!r}")


def rest(lines) -> list[tuple[str, dict[str, Any]]]:
    return list(parse_sse(lines))


def new_session(client: TestClient) -> str:
    response = client.post(f"{CHAT_PREFIX}/sessions", json={})
    assert response.status_code == 201, response.text
    return response.json()["data"]["session_id"]


def send(client: TestClient, session_id: str, content: str = "分析会员提醒规则"):
    return client.stream(
        "POST", f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": content}
    )


def parse_sse(lines) -> Generator[tuple[str, dict[str, Any]], None, None]:
    """Parse SSE frames the way a browser client does."""
    event: str | None = None
    data: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r")
        if line == "":
            if event is not None and data:
                yield event, json.loads("\n".join(data))
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if event is not None and data:
        yield event, json.loads("\n".join(data))


def read_all(stream) -> list[tuple[str, dict[str, Any]]]:
    return list(parse_sse(stream.iter_lines()))


def wait_finished(client: TestClient, session_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"{CHAT_PREFIX}/sessions/{session_id}/messages").json()["data"]
        if data["status"] in {"idle", "blocked", "save_failed"}:
            return data
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish in {timeout}s")


def run_row(engine, run_id: str):
    from app.db.models import ChatRun

    with engine.connect() as connection:
        return connection.execute(select(ChatRun).where(ChatRun.id == run_id)).mappings().one()


def session_row(engine, session_id: str):
    from app.db.models import ChatSession

    with engine.connect() as connection:
        return connection.execute(
            select(ChatSession).where(ChatSession.id == session_id)
        ).mappings().one()
