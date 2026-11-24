from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_db
from app.main import create_app


class StubSession:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def execute(self, statement):  # noqa: ANN001, ARG002
        if self.fail:
            raise SQLAlchemyError("connection string with secret-password")


def build_client(fail_database: bool = False, extra_app=None) -> TestClient:
    app = create_app()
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


def add_test_routes(app: FastAPI) -> None:
    @app.get("/api/v1/test/echo")
    def echo(request: Request, keyword: str):
        return {"request_id": request.state.request_id, "keyword": keyword}

    @app.get("/api/v1/test/crash")
    def crash():
        raise RuntimeError("sensitive crash detail")
