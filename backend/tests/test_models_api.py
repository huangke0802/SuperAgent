from __future__ import annotations

import stat
import subprocess
from typing import Any, Generator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db import session as db_session
from app.db.base import Base
from app.db.models import (
    ChatSession,
    CliProviderBinding,
    ModelProvider,
    ProviderModel,
    User,
    utc_now,
)
from app.main import create_app
from app.models import client as model_client
from app.models.runtime_env import resolve_runtime_selection
from app.models.presets import TIANYI_MODELS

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
CLI_KEYS = ["claude", "kimi", "local", "qoder", "qwen", "zcode"]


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


def onboard(client: TestClient, slug: str) -> dict[str, Any]:
    created = client.post(
        f"{AUTH}/register",
        json={"organization_name": f"{slug} org", "organization_slug": slug},
        headers=CSRF_HEADERS,
    )
    assert created.status_code == 200, created.text
    login = client.post(
        f"{AUTH}/login",
        json={
            "organization_slug": slug,
            "username": slug,
            "password": created.json()["data"]["temporary_password"],
        },
        headers=CSRF_HEADERS,
    )
    assert login.status_code == 200, login.text
    password = "new-password-123"
    changed = client.post(
        f"{AUTH}/change-password",
        json={
            "current_password": created.json()["data"]["temporary_password"],
            "new_password": password,
            "confirm_password": password,
        },
        headers=CSRF_HEADERS,
    )
    assert changed.status_code == 200, changed.text
    return changed.json()["data"]


def make_provider(
    client: TestClient,
    *,
    name: str = "Prod Provider",
    base_url: str = "https://models.example.com",
    models_url: str = "https://models.example.com/v1/models",
    protocol: str = "anthropic",
    kind: str = "official",
    vendor: str = "vendor-a",
    model_source: str = "auto",
) -> Any:
    return client.post(
        f"{MODELS}/providers",
        json={
            "name": name,
            "kind": kind,
            "vendor": vendor,
            "protocol": protocol,
            "base_url": base_url,
            "models_url": models_url,
            "api_key": API_KEY,
            "model_source": model_source,
        },
        headers=CSRF_HEADERS,
    )


def make_binding(client: TestClient, provider_id: str, cli_key: str = "claude") -> Any:
    return client.post(
        f"{MODELS}/bindings",
        json={"cli_key": cli_key, "provider_id": provider_id, "priority": 5},
        headers=CSRF_HEADERS,
    )


def test_cli_engines_list_and_check(models_env, monkeypatch) -> None:
    client, _, session_factory = models_env
    onboard(client, "cli-org")

    response = client.get(f"{MODELS}/cli-engines")
    assert response.status_code == 200, response.text
    engines = response.json()["data"]["engines"]
    assert [item["key"] for item in engines] == CLI_KEYS
    assert all("tianyi" not in item["key"] and "天翼" not in item["label"] for item in engines)
    by_key = {item["key"]: item for item in engines}
    assert by_key["claude"]["program"] == "claude"
    assert "@anthropic-ai/claude-code@latest" in by_key["claude"]["install_command"]
    assert by_key["claude"]["config_home_env"] == "CLAUDE_CONFIG_DIR"
    assert by_key["kimi"]["config_home_env"] == "KIMI_CODE_HOME"
    assert by_key["zcode"]["program"] == "zcode"
    assert by_key["qwen"]["program"] == "qwen"
    assert by_key["qoder"]["program"] == "qodercn"
    assert by_key["local"]["installed"] is False
    assert by_key["claude"]["supports_resume"] is True
    assert by_key["zcode"]["supports_resume"] is False

    with session_factory() as db:
        assert len(db.scalars(select(ProviderModel)).all()) == 0  # no accidental seed models

    calls: list[list[str]] = []

    def fake_run(args, **kwargs):  # noqa: ANN001, ARG001
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="claude 2.1.69 (Claude Code)\n", stderr="")

    monkeypatch.setattr("app.models.service.subprocess.run", fake_run)
    checked = client.post(f"{MODELS}/cli-engines/claude/check", headers=CSRF_HEADERS)
    assert checked.status_code == 200, checked.text
    engine = checked.json()["data"]["engine"]
    assert engine["installed"] is True
    assert engine["version"] == "claude 2.1.69 (Claude Code)"
    assert calls == [["claude", "--version"]]

    def missing(args, **kwargs):  # noqa: ANN001, ARG001
        raise FileNotFoundError(args[0])

    monkeypatch.setattr("app.models.service.subprocess.run", missing)
    missing_response = client.post(f"{MODELS}/cli-engines/zcode/check", headers=CSRF_HEADERS)
    assert missing_response.status_code == 200, missing_response.text
    assert missing_response.json()["data"]["engine"]["installed"] is False
    assert client.post(
        f"{MODELS}/cli-engines/tianyi/check", headers=CSRF_HEADERS
    ).status_code == 422


def test_provider_crud_masking_refresh_and_cascade(models_env) -> None:
    client, upstream, session_factory = models_env
    onboard(client, "provider-org")

    response = make_provider(client)
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    provider = body["provider"]
    provider_id = provider["id"]
    assert provider["api_key_masked"] == MASKED_KEY
    assert provider["api_key_configured"] is True
    assert provider["status"] == "ready"
    assert provider["model_count"] == 2
    assert [item["call_name"] for item in body["models"]] == ["a-model", "b-model"]
    assert body["models"][1]["call_id"] == "b-model"
    assert body["models"][0]["capabilities"] == ["reasoning"]
    assert API_KEY not in response.text
    assert upstream.requests[0].headers["Authorization"] == f"Bearer {API_KEY}"

    with session_factory() as db:
        encrypted = db.scalar(select(ModelProvider.api_key_cipher))
    assert encrypted and encrypted != API_KEY
    assert encrypted not in response.text

    listed = client.get(f"{MODELS}/providers").json()["data"]["providers"]
    assert [item["id"] for item in listed] == [provider_id]
    assert listed[0]["api_key_masked"] == MASKED_KEY

    patch = client.patch(
        f"{MODELS}/providers/{provider_id}",
        json={"api_key": "", "name": "Renamed"},
        headers=CSRF_HEADERS,
    )
    assert patch.status_code == 200, patch.text
    patched = patch.json()["data"]["provider"]
    assert patched["api_key_masked"] == MASKED_KEY
    assert patched["name"] == "Renamed"
    assert API_KEY not in patch.text

    with session_factory() as db:
        identity_id = db.scalar(
            select(ModelProvider.identity_id).where(ModelProvider.id == provider_id)
        )
    with session_factory() as db, db.begin():
        db.add(
            ChatSession(
                id="session-1",
                identity_id=identity_id,
                agent_id="agent",
                title="t",
                workspace_ref="chat/session-1",
                status="idle",
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
    binding = make_binding(client, provider_id).json()["data"]["binding"]
    with session_factory() as db, db.begin():
        session = db.get(ChatSession, "session-1")
        session.binding_id = binding["id"]
    model_id = body["models"][0]["id"]
    client.patch(
        f"{MODELS}/bindings/{binding['id']}",
        json={"default_model_id": model_id},
        headers=CSRF_HEADERS,
    )

    upstream.status = 401
    refreshed = client.post(
        f"{MODELS}/providers/{provider_id}/refresh", headers=CSRF_HEADERS, json=None
    )
    assert refreshed.status_code == 200, refreshed.text
    failed = refreshed.json()["data"]
    assert failed["models"] == []
    assert failed["provider"]["status"] == "error"
    assert failed["provider"]["last_error"] == "模型列表获取失败，请检查地址与 API Key"
    assert UPSTREAM_SECRET not in refreshed.text
    assert API_KEY not in refreshed.text
    binding_after = client.get(f"{MODELS}/bindings").json()["data"]["bindings"][0]
    assert binding_after["default_model_id"] is None

    deleted = client.request(
        "DELETE", f"{MODELS}/providers/{provider_id}", headers=CSRF_HEADERS
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"] == {}
    assert client.get(f"{MODELS}/providers/{provider_id}/models").status_code == 404
    with session_factory() as db:
        assert db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id)) is None
        assert db.scalar(select(ProviderModel).where(ProviderModel.provider_id == provider_id)) is None
        assert db.scalar(select(CliProviderBinding).where(CliProviderBinding.provider_id == provider_id)) is None
        assert db.get(ChatSession, "session-1").binding_id is None


def test_tianyi_relay_uses_static_seven_models(models_env) -> None:
    client, upstream, session_factory = models_env
    onboard(client, "relay-org")

    response = make_provider(
        client,
        name="天翼 Token Plan",
        kind="relay",
        vendor="ctyun",
        base_url="https://ai.ctaigw.cn/coding",
        models_url="https://ai.ctaigw.cn/coding/v1/models",
        protocol="anthropic",
        model_source="static",
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["provider"]["kind"] == "relay"
    assert data["provider"]["model_source"] == "static"
    assert data["provider"]["status"] == "ready"
    assert {item["call_name"] for item in data["models"]} == set(TIANYI_MODELS)
    assert len(data["models"]) == 7
    assert all(item["call_id"] == "" for item in data["models"])
    assert upstream.requests == []  # static list: never discover from /models

    with session_factory() as db:
        assert db.scalar(select(ModelProvider).where(ModelProvider.name == "天翼 Token Plan")).vendor == "ctyun"

    refreshed = client.post(
        f"{MODELS}/providers/{data['provider']['id']}/refresh", headers=CSRF_HEADERS, json=None
    )
    assert refreshed.status_code == 200, refreshed.text
    assert {item["call_name"] for item in refreshed.json()["data"]["models"]} == set(TIANYI_MODELS)
    assert upstream.requests == []
    assert API_KEY not in refreshed.text

    openai_provider = make_provider(
        client,
        name="天翼 OpenAI",
        kind="relay",
        vendor="ctyun",
        base_url="https://ai.ctaigw.cn/coding/v1",
        protocol="openai",
        models_url="https://ai.ctaigw.cn/coding/v1/models",
        model_source="static",
    )
    assert openai_provider.status_code == 200, openai_provider.text
    assert len(openai_provider.json()["data"]["models"]) == 7


def test_bindings_selections_and_session_selection(models_env, tmp_path) -> None:
    client, _, session_factory = models_env
    onboard(client, "binding-org")
    provider = make_provider(client).json()["data"]
    provider_id = provider["provider"]["id"]
    bind = make_binding(client, provider_id, cli_key="claude")
    assert bind.status_code == 200, bind.text
    binding = bind.json()["data"]["binding"]
    assert binding["provider_name"] == "Prod Provider"
    assert binding["priority"] == 5
    assert binding["enabled"] is True
    assert len(binding["models"]) == 2

    listed = client.get(f"{MODELS}/bindings").json()["data"]["bindings"]
    assert [item["id"] for item in listed] == [binding["id"]]

    selections = client.get(f"{MODELS}/selections").json()["data"]["selections"]
    assert len(selections) == 1
    assert selections[0]["cli_key"] == "claude"
    assert selections[0]["cli_label"] == "Claude Code"
    assert selections[0]["binding_id"] == binding["id"]
    assert len(selections[0]["models"]) == 2

    model_id = provider["models"][1]["id"]
    assert client.patch(
        f"{MODELS}/bindings/{binding['id']}",
        json={"default_model_id": model_id, "enabled": True},
        headers=CSRF_HEADERS,
    ).status_code == 200
    assert client.patch(
        f"{MODELS}/bindings/{binding['id']}",
        json={"default_model_id": "not-a-model"},
        headers=CSRF_HEADERS,
    ).status_code == 422

    with session_factory() as db:
        identity_id = db.scalar(
            select(ModelProvider.identity_id).where(ModelProvider.id == provider_id)
        )
    with session_factory() as db, db.begin():
        db.add(
            ChatSession(
                id="selection-session",
                identity_id=identity_id,
                agent_id="agent",
                title="t",
                workspace_ref="chat/selection-session",
                status="idle",
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    chosen = client.post(
        f"{MODELS}/selections",
        json={
            "cli_key": "claude",
            "binding_id": binding["id"],
            "model_ref": model_id,
            "session_id": "selection-session",
        },
        headers=CSRF_HEADERS,
    )
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["data"] == {
        "cli_key": "claude",
        "binding_id": binding["id"],
        "model_ref": model_id,
    }
    with session_factory() as db:
        session = db.get(ChatSession, "selection-session")
        assert session.cli_key == "claude"
        assert session.binding_id == binding["id"]
        assert session.model_ref == model_id

    selection = resolve_runtime_selection(
        identity_id,
        session_id="selection-session",
        workspace=workspace,
    )
    assert selection.cli_key == "claude"
    assert selection.model_id == "b-model"
    assert selection.extra_env["SUPERAGENT_API_KEY"] == API_KEY
    assert selection.extra_env["CLAUDE_CONFIG_DIR"] == str(workspace / ".cli-home" / "claude")
    settings = workspace / ".cli-home" / "claude" / "settings.json"
    assert settings.is_file()
    # Claude has no api_key_env option: the file is 0600 and the key is also
    # injected into the process through the Docker env-file.
    assert API_KEY in settings.read_text(encoding="utf-8")
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600

    assert client.delete(
        f"{MODELS}/bindings/{binding['id']}", headers=CSRF_HEADERS
    ).status_code == 200
    assert client.get(f"{MODELS}/selections").json()["data"]["selections"] == []
    assert client.post(
        f"{MODELS}/selections",
        json={"cli_key": "claude", "binding_id": binding["id"], "model_ref": model_id},
        headers=CSRF_HEADERS,
    ).status_code == 404


def test_selection_accepts_call_id_alias(models_env) -> None:
    client, _, session_factory = models_env
    onboard(client, "call-id-org")
    provider = make_provider(client, name="Call ID Provider").json()["data"]
    provider_id = provider["provider"]["id"]

    with session_factory() as db, db.begin():
        row = db.scalar(
            select(ProviderModel).where(
                ProviderModel.provider_id == provider_id,
                ProviderModel.call_name == "a-model",
            )
        )
        assert row is not None
        row.call_id = "call-a"  # distinct from both the internal id and call_name
        model_id = row.id
        identity_id = db.scalar(
            select(ModelProvider.identity_id).where(ModelProvider.id == provider_id)
        )
        db.add(
            ChatSession(
                id="call-id-session",
                identity_id=identity_id,
                agent_id="agent",
                title="t",
                workspace_ref="chat/call-id-session",
                status="idle",
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )

    binding = make_binding(client, provider_id).json()["data"]["binding"]
    response = client.post(
        f"{MODELS}/selections",
        json={
            "cli_key": "claude",
            "binding_id": binding["id"],
            "model_ref": "call-a",
            "session_id": "call-id-session",
        },
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["model_ref"] == model_id

    with session_factory() as db:
        # A session-scoped choice never changes the organization default.
        assert db.get(CliProviderBinding, binding["id"]).default_model_id is None
        session = db.get(ChatSession, "call-id-session")
        assert session.cli_key == "claude"
        assert session.binding_id == binding["id"]
        assert session.model_ref == model_id


def test_non_admin_can_select_model_for_own_session(models_env) -> None:
    client, _, session_factory = models_env
    slug = "member-select-org"
    onboard(client, slug)
    provider = make_provider(client).json()["data"]["provider"]
    binding = make_binding(client, provider["id"]).json()["data"]["binding"]
    refreshed = client.post(
        f"{MODELS}/providers/{provider['id']}/refresh", headers=CSRF_HEADERS, json=None
    )
    assert refreshed.status_code == 200, refreshed.text
    models = refreshed.json()["data"]["models"]
    assert len(models) >= 2
    default_id, chosen_id = models[0]["id"], models[1]["id"]
    changed = client.patch(
        f"{MODELS}/bindings/{binding['id']}",
        json={"default_model_id": default_id},
        headers=CSRF_HEADERS,
    )
    assert changed.status_code == 200, changed.text

    with session_factory() as db, db.begin():
        user = db.scalar(select(User).where(User.username == slug))
        assert user is not None
        identity_id = slug
        user.is_admin = False
        db.add(
            ChatSession(
                id="member-session",
                identity_id=identity_id,
                agent_id="agent",
                title="t",
                workspace_ref="chat/member-session",
                status="idle",
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )

    chosen = client.post(
        f"{MODELS}/selections",
        json={
            "cli_key": "claude",
            "binding_id": binding["id"],
            "model_ref": chosen_id,
            "session_id": "member-session",
        },
        headers=CSRF_HEADERS,
    )
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["data"]["model_ref"] == chosen_id
    with session_factory() as db:
        binding_row = db.get(CliProviderBinding, binding["id"])
        session = db.get(ChatSession, "member-session")
        assert binding_row is not None and binding_row.default_model_id == default_id
        assert session is not None and session.model_ref == chosen_id

    onboard(client, "member-other-org")
    denied = client.post(
        f"{MODELS}/selections",
        json={
            "cli_key": "claude",
            "binding_id": binding["id"],
            "model_ref": chosen_id,
            "session_id": "member-session",
        },
        headers=CSRF_HEADERS,
    )
    assert denied.status_code == 404, denied.text


def test_non_admin_writes_are_forbidden(models_env) -> None:
    client, _, session_factory = models_env
    onboard(client, "non-admin-org")
    with session_factory() as db, db.begin():
        user = db.scalar(select(User).where(User.username == "non-admin-org"))
        assert user is not None
        user.is_admin = False

    assert make_provider(client).status_code == 403
    assert client.get(f"{MODELS}/providers").status_code == 200
    assert client.get(f"{MODELS}/cli-engines").status_code == 200
    assert client.post(
        f"{MODELS}/cli-engines/claude/check", headers=CSRF_HEADERS
    ).status_code == 403
    assert client.post(
        f"{MODELS}/bindings",
        json={"cli_key": "claude", "provider_id": "p"},
        headers=CSRF_HEADERS,
    ).status_code == 403
    assert client.post(
        f"{MODELS}/selections",
        json={"cli_key": "claude", "binding_id": "b", "model_ref": "m"},
        headers=CSRF_HEADERS,
    ).status_code == 403


def test_cross_organization_resources_are_invisible(models_env) -> None:
    client, _, _ = models_env
    onboard(client, "org-one")
    provider = make_provider(client).json()["data"]["provider"]
    binding = make_binding(client, provider["id"]).json()["data"]["binding"]
    onboard(client, "org-two")

    assert client.get(f"{MODELS}/providers").json()["data"]["providers"] == []
    assert client.get(f"{MODELS}/bindings").json()["data"]["bindings"] == []
    assert client.get(f"{MODELS}/selections").json()["data"]["selections"] == []
    for method, path, payload in (
        ("GET", f"{MODELS}/providers/{provider['id']}/models", None),
        ("PATCH", f"{MODELS}/providers/{provider['id']}", {"name": "steal"}),
        ("POST", f"{MODELS}/providers/{provider['id']}/refresh", None),
        ("DELETE", f"{MODELS}/providers/{provider['id']}", None),
        ("PATCH", f"{MODELS}/bindings/{binding['id']}", {"priority": 9}),
        ("DELETE", f"{MODELS}/bindings/{binding['id']}", None),
        (
            "POST",
            f"{MODELS}/selections",
            {"cli_key": "claude", "binding_id": binding["id"], "model_ref": "a-model"},
        ),
    ):
        response = client.request(method, path, json=payload, headers=CSRF_HEADERS)
        assert response.status_code == 404, (method, path, response.text)
        assert response.json()["code"] == "MODEL_NOT_FOUND"


def test_unknown_cli_key_and_invalid_protocol(models_env) -> None:
    client, _, _ = models_env
    onboard(client, "validation-org")
    response = make_provider(client, protocol="unknown")
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert client.post(
        f"{MODELS}/bindings",
        json={"cli_key": "tianyi", "provider_id": "p"},
        headers=CSRF_HEADERS,
    ).status_code == 422


def test_migration_0010_converts_legacy_presets(monkeypatch) -> None:
    """The 0009 -> 0010 upgrade copies legacy sources into the three layers."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.engine import make_url

    from tests import chat_helpers

    base_url = make_url(chat_helpers.test_database_url())
    schema = "superagent_migration_test"
    url = base_url.set(database=schema).render_as_string(hide_password=False)
    monkeypatch.setenv("CHAT_TEST_DATABASE_URL", url)
    engine = chat_helpers.create_chat_database()
    alembic = Config("/home/linux/SuperAgent/backend/alembic.ini")
    try:
        monkeypatch.setattr(settings, "db_name", schema)
        command.downgrade(alembic, "0009")
        from app.models.crypto import encrypt_api_key

        with engine.begin() as connection:
            now = utc_now()
            connection.execute(
                text(
                    "INSERT INTO organizations (id,name,slug,identity_id,created_at) "
                    "VALUES ('org-1','Org','org-1','identity-1',:now)"
                ),
                {"now": now},
            )
            connection.execute(
                text(
                    "INSERT INTO chat_sessions (id,identity_id,agent_id,title,workspace_ref,"
                    "status,cli_type,created_at,updated_at) "
                    "VALUES ('sess-1','identity-1','agent','t','chat/sess-1','idle','claude',:now,:now)"
                ),
                {"now": now},
            )
            for source_id, preset, name, base, catalog_id in (
                ("src-tianyi", "tianyi", "Legacy Tianyi", "https://ai.ctaigw.cn/coding", ""),
                ("src-glm", "glm", "Legacy GLM", "https://open.bigmodel.cn/api/anthropic", "glm-test"),
            ):
                connection.execute(
                    text(
                        "INSERT INTO model_sources (id,identity_id,name,preset,cli_label,base_url,"
                        "models_url,api_key_encrypted,enabled,selected_model_id,created_at,updated_at) "
                        "VALUES (:id,'identity-1',:name,:preset,'legacy',:base,'',:cipher,1,"
                        ":selected,:now,:now)"
                    ),
                    {
                        "id": source_id,
                        "name": name,
                        "preset": preset,
                        "base": base,
                        "cipher": encrypt_api_key(API_KEY),
                        "selected": catalog_id,
                        "now": now,
                    },
                )
                if catalog_id:
                    connection.execute(
                        text(
                            "INSERT INTO model_catalog (id,identity_id,source_id,model_id,name,"
                            "description,available,created_at,updated_at) "
                            "VALUES (:id,'identity-1',:source,:model,:model,'',1,:now,:now)"
                        ),
                        {
                            "id": "cat-1",
                            "source": source_id,
                            "model": catalog_id,
                            "now": now,
                        },
                    )
        command.upgrade(alembic, "0010")

        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert revision == "0010"
            assert connection.execute(
                text("SELECT COUNT(*) FROM model_sources")
            ).scalar_one() == 2  # legacy tables are kept for one version

            tianyi = connection.execute(
                text(
                    "SELECT id,kind,protocol,model_source FROM model_providers "
                    "WHERE name='Legacy Tianyi'"
                )
            ).one()
            assert tuple(tianyi)[1:] == ("relay", "anthropic", "static")
            assert connection.execute(
                text(
                    "SELECT COUNT(*) FROM provider_models WHERE provider_id=:pid"
                ),
                {"pid": tianyi[0]},
            ).scalar_one() == 7
            tianyi_binding = connection.execute(
                text(
                    "SELECT cli_key FROM cli_provider_bindings WHERE provider_id=:pid"
                ),
                {"pid": tianyi[0]},
            ).scalar_one()
            assert tianyi_binding == "claude"

            glm = connection.execute(
                text(
                    "SELECT id FROM model_providers WHERE name='Legacy GLM'"
                )
            ).scalar_one()
            glm_binding = connection.execute(
                text(
                    "SELECT cli_key,default_model_id FROM cli_provider_bindings "
                    "WHERE provider_id=:pid"
                ),
                {"pid": glm},
            ).one()
            assert glm_binding[0] == "zcode"
            selected = connection.execute(
                text(
                    "SELECT call_name FROM provider_models WHERE id=:id"
                ),
                {"id": glm_binding[1]},
            ).scalar_one()
            assert selected == "glm-test"
            session = connection.execute(
                text("SELECT cli_key,binding_id,model_ref FROM chat_sessions WHERE id='sess-1'")
            ).one()
            assert session[0] == "claude"
            assert session[1]  # bound to the migrated Claude/relay binding
    finally:
        chat_helpers.drop_chat_database(engine)
