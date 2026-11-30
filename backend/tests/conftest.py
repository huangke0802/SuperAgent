from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.db.session import get_db
from app.main import create_app


class StubSession:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def execute(self, statement):  # noqa: ANN001, ARG002
        if self.fail:
            raise SQLAlchemyError("connection string with secret-password")


@pytest.fixture(autouse=True)
def auth_disabled_by_default(monkeypatch) -> None:
    """Legacy chat/task/automation tests must not need a login session."""
    monkeypatch.setattr(settings, "auth_enabled", False)


def build_client(fail_database: bool = False, extra_app=None) -> TestClient:
    # Health and contract tests do not need the chat service or a database.
    app = create_app(chat_enabled=False)
    if extra_app is not None:
        extra_app(app)

    def override_get_db() -> Generator[StubSession, None, None]:
        yield StubSession(fail=fail_database)

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    with build_client() as test_client:
        yield test_client


@pytest.fixture
def database_down_client() -> Generator[TestClient, None, None]:
    with build_client(fail_database=True) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def chat_database():
    """A separate, empty, migrated MySQL schema for chat tests (skipped if unavailable)."""
    from tests.chat_helpers import create_chat_database, drop_chat_database

    engine = create_chat_database()
    yield engine
    drop_chat_database(engine)


@pytest.fixture
def chat_env(chat_database, tmp_path, monkeypatch) -> Generator[TestClient, None, None]:
    """The real app (chat enabled) bound to the test database."""
    from tests.chat_helpers import build_chat_env

    with build_chat_env(chat_database, tmp_path, monkeypatch) as client:
        yield client


def add_test_routes(app: FastAPI) -> None:
    @app.get("/api/v1/test/echo")
    def echo(request: Request, keyword: str):
        return {"request_id": request.state.request_id, "keyword": keyword}

    @app.get("/api/v1/test/crash")
    def crash():
        raise RuntimeError("sensitive crash detail")
