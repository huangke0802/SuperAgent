from __future__ import annotations

from typing import Any, Generator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.auth.security import hash_password
from app.core.config import settings
from app.db import session as db_session
from app.db.base import Base
from app.db.models import ModelCatalog, ModelSource, User
from app.main import create_app
from app.models import client as model_client
from app.models.runtime_env import active_env_for_identity

MODELS = "/api/v1/models"
AUTH = "/api/v1/auth"
CSRF_HEADERS = {"X-Requested-With": "SuperAgent"}
API_KEY = "abcd12345678901234181f"
MASKED_KEY = "abcd****181f"
UPSTREAM_SECRET = "upstream-secret-must-never-appear"
DEFAULT_MODELS = {
    "data": [
        {"id": "b-model", "owned_by": "provider-b", "context_length": 4096},
        {"id": "a-model", "owned_by": "provider-a", "supports_reasoning": True},
    ]
}


class Upstream:
    def __init__(self) -> None:
        self.status = 200
        self.payload: dict[str, Any] = DEFAULT_MODELS
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text=f"{UPSTREAM_SECRET}: denied")
        return httpx.Response(200, json=self.payload)


@pytest.fixture
def models_env(monkeypatch, tmp_path) -> Generator[tuple[TestClient, Upstream, Any], None, None]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'models_test.db'}",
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
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_cookie_secure", False)
    monkeypatch.setattr(settings, "auth_session_ttl_seconds", 3600)
    monkeypatch.setattr(settings, "auth_bootstrap_password", "")
    monkeypatch.setattr(settings, "model_api_key_secret", "test-model-secret")
    monkeypatch.setattr(model_client, "resolve_host", lambda host, port: ["93.184.216.34"])
    upstream = Upstream()

    def build_test_client(*, transport=None, timeout=None) -> httpx.Client:
        return httpx.Client(
            transport=httpx.MockTransport(upstream.handler),
            timeout=5,
            follow_redirects=False,
        )

    monkeypatch.setattr(model_client, "build_client", build_test_client)
    app = create_app(chat_enabled=False)
    with TestClient(app) as client:
        yield client, upstream, test_session
    engine.dispose()


def register(client: TestClient, slug: str) -> dict[str, Any]:
    response = client.post(
        f"{AUTH}/register",
        json={"organization_name": f"{slug} org", "organization_slug": slug},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def onboard(client: TestClient, slug: str) -> dict[str, Any]:
    created = register(client, slug)
    response = client.post(
        f"{AUTH}/login",
        json={
            "organization_slug": slug,
            "username": slug,
            "password": created["temporary_password"],
        },
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    password = "new-password-123"
    changed = client.post(
        f"{AUTH}/change-password",
        json={
            "current_password": created["temporary_password"],
            "new_password": password,
            "confirm_password": password,
        },
        headers=CSRF_HEADERS,
    )
    assert changed.status_code == 200, changed.text
    return changed.json()["data"]


def create_source(
    client: TestClient,
    *,
    preset: str = "glm",
    name: str = "Prod GLM",
    api_key: str = API_KEY,
    enabled: bool = False,
    models_url: str | None = None,
) -> Any:
    payload: dict[str, Any] = {
        "preset": preset,
        "name": name,
        "api_key": api_key,
        "enabled": enabled,
    }
    if models_url is not None:
        payload["models_url"] = models_url
    return client.post(f"{MODELS}/sources", json=payload, headers=CSRF_HEADERS)


def test_presets_contract(models_env) -> None:
    client, _, _ = models_env
    onboard(client, "model-org")
    response = client.get(f"{MODELS}/presets")
    assert response.status_code == 200, response.text
    presets = response.json()["data"]["presets"]
    assert [item["key"] for item in presets] == [
        "glm",
        "kimi",
        "qwen",
        "qoder",
        "tianyi",
    ]
    by_key = {item["key"]: item for item in presets}
    assert by_key["glm"] == {
        "key": "glm",
        "label": "GLM (智谱)",
        "cli_program": "claude",
        "models_url": "https://open.bigmodel.cn/api/paas/v4/models",
        "base_url": "https://open.bigmodel.cn/api/anthropic",
        "env_template": {
            "ANTHROPIC_AUTH_TOKEN": "{api_key}",
            "ANTHROPIC_BASE_URL": "{base_url}",
        },
        "supports_runtime": True,
    }
    assert by_key["qoder"]["cli_program"] == "qoder"
    assert by_key["qoder"]["models_url"] == ""
    assert by_key["qoder"]["env_template"] == {}
    assert by_key["qoder"]["supports_runtime"] is False
    assert by_key["tianyi"]["models_url"] == "https://ai.ctaigw.cn/coding/v1/models"


def test_create_mask_edit_refresh_delete(models_env) -> None:
    client, upstream, session_factory = models_env
    onboard(client, "model-org")

    response = create_source(client, enabled=True)
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    source = body["source"]
    source_id = source["id"]
    assert source["api_key_masked"] == MASKED_KEY
    assert source["api_key_configured"] is True
    assert source["status"] == "ready"
    assert source["model_count"] == 2
    assert source["last_fetched_at"] is not None
    assert [item["id"] for item in body["models"]] == ["a-model", "b-model"]
    assert API_KEY not in response.text
    assert upstream.requests[0].headers["Authorization"] == f"Bearer {API_KEY}"

    with session_factory() as db:
        encrypted = db.scalar(select(ModelSource.api_key_encrypted))
    assert encrypted and encrypted != API_KEY
    assert encrypted not in response.text

    listed = client.get(f"{MODELS}/sources").json()["data"]["sources"]
    assert [item["id"] for item in listed] == [source_id]
    assert listed[0]["api_key_masked"] == MASKED_KEY

    patch = client.patch(
        f"{MODELS}/sources/{source_id}",
        json={"api_key": "", "enabled": True, "selected_model_id": "b-model"},
        headers=CSRF_HEADERS,
    )
    assert patch.status_code == 200, patch.text
    updated = patch.json()["data"]["source"]
    assert updated["api_key_masked"] == MASKED_KEY
    assert updated["selected_model_id"] == "b-model"
    assert API_KEY not in patch.text

    identity = client.get(f"{AUTH}/me").json()["data"]["identity_id"]
    env, model_id, model_ids = active_env_for_identity(identity)
    assert model_id == "b-model"
    assert model_ids == ["a-model", "b-model"]
    assert env["ANTHROPIC_AUTH_TOKEN"] == API_KEY
    assert env["ANTHROPIC_BASE_URL"] == "https://open.bigmodel.cn/api/anthropic"
    assert env["ANTHROPIC_MODEL"] == "b-model"

    upstream.status = 401
    refreshed = client.post(
        f"{MODELS}/sources/{source_id}/refresh",
        headers=CSRF_HEADERS,
        json=None,
    )
    assert refreshed.status_code == 200, refreshed.text
    failed = refreshed.json()["data"]
    assert failed["models"] == []
    assert failed["source"]["status"] == "error"
    assert failed["source"]["last_error"] == "模型列表获取失败，请检查地址与 API Key"
    assert failed["source"]["selected_model_id"] is None
    assert UPSTREAM_SECRET not in refreshed.text
    assert API_KEY not in refreshed.text

    deleted = client.request(
        "DELETE", f"{MODELS}/sources/{source_id}", headers=CSRF_HEADERS
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"] == {}
    assert client.get(f"{MODELS}/sources/{source_id}/models").status_code == 404
    with session_factory() as db:
        assert db.scalar(select(ModelSource).where(ModelSource.id == source_id)) is None
        assert db.scalar(select(ModelCatalog).where(ModelCatalog.source_id == source_id)) is None


def test_create_failure_saves_source_without_echoing_upstream(models_env, caplog) -> None:
    client, upstream, _ = models_env
    onboard(client, "model-org")
    upstream.status = 401
    with caplog.at_level("WARNING"):
        response = create_source(client, name="Bad GLM")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["models"] == []
    assert data["source"]["last_error"] == "模型列表获取失败，请检查地址与 API Key"
    assert UPSTREAM_SECRET not in response.text
    assert UPSTREAM_SECRET not in caplog.text
    assert API_KEY not in response.text
    assert len(client.get(f"{MODELS}/sources").json()["data"]["sources"]) == 1


def test_selected_model_must_exist_in_catalog(models_env) -> None:
    client, _, _ = models_env
    onboard(client, "model-org")
    source_id = create_source(client).json()["data"]["source"]["id"]
    response = client.patch(
        f"{MODELS}/sources/{source_id}",
        json={"selected_model_id": "not-in-catalog"},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    detail = client.get(f"{MODELS}/sources/{source_id}/models").json()["data"]
    assert [item["id"] for item in detail["models"]] == ["a-model", "b-model"]


def test_non_admin_write_is_forbidden(models_env) -> None:
    client, _, session_factory = models_env
    onboard(client, "model-org")
    with session_factory() as db, db.begin():
        user = db.scalar(select(User).where(User.username == "model-org"))
        assert user is not None
        user.is_admin = False
    response = create_source(client)
    assert response.status_code == 403
    assert response.json()["code"] == "MODEL_ADMIN_REQUIRED"
    assert client.get(f"{MODELS}/presets").status_code == 200


def test_cross_organization_sources_are_invisible(models_env) -> None:
    client, _, _ = models_env
    first = onboard(client, "org-one")
    source_id = create_source(client, name="Org One GLM").json()["data"]["source"]["id"]
    assert first["is_admin"] is True

    onboard(client, "org-two")
    assert client.get(f"{MODELS}/sources").json()["data"]["sources"] == []
    for method, path, payload in (
        ("GET", f"{MODELS}/sources/{source_id}/models", None),
        ("PATCH", f"{MODELS}/sources/{source_id}", {"enabled": False}),
        ("POST", f"{MODELS}/sources/{source_id}/refresh", None),
        ("DELETE", f"{MODELS}/sources/{source_id}", None),
    ):
        response = client.request(method, path, json=payload, headers=CSRF_HEADERS)
        assert response.status_code == 404, (method, response.text)
        assert response.json()["code"] == "MODEL_NOT_FOUND"
