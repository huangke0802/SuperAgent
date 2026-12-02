"""Tests for System Settings → 连接配置 and its read-only connector rows."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings

INTEGRATIONS = "/api/v1/admin/integrations"
CONNECTORS = "/api/v1/connectors"


@pytest.fixture(autouse=True)
def integration_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "connector_encryption_secret", "test-integration-secret")


def _integration(client: TestClient, key: str) -> dict[str, Any]:
    response = client.get(INTEGRATIONS)
    assert response.status_code == 200
    rows = response.json()["data"]["integrations"]
    return next(row for row in rows if row["key"] == key)


def test_integrations_are_definitions_not_credentials(chat_env: TestClient) -> None:
    row = _integration(chat_env, "github")
    assert row["name"] == "GitHub"
    assert row["enabled"] is False
    assert row["configured"] is False
    assert row["callback_url"].endswith("/api/v1/oauth/github/callback")
    assert [field["key"] for field in row["fields"]] == ["clientId", "clientSecret"]
    secret = row["fields"][1]
    assert secret["secret"] is True
    assert secret["value"] is None
    assert secret["set"] is False


def test_enabling_without_required_fields_is_refused(chat_env: TestClient) -> None:
    response = chat_env.put(
        f"{INTEGRATIONS}/github", json={"enabled": True, "values": {"clientId": "id"}}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_saving_a_company_app_hides_the_secret(chat_env: TestClient) -> None:
    response = chat_env.put(
        f"{INTEGRATIONS}/github",
        json={
            "enabled": True,
            "values": {"clientId": "client-123", "clientSecret": "very-secret"},
        },
    )
    assert response.status_code == 200
    row = response.json()["data"]
    assert row["enabled"] is True
    assert row["configured"] is True
    secret = row["fields"][1]
    assert secret["value"] is None
    assert secret["set"] is True
    assert "very-secret" not in response.text


def test_blank_secret_keeps_the_stored_value(chat_env: TestClient) -> None:
    chat_env.put(
        f"{INTEGRATIONS}/github",
        json={
            "enabled": True,
            "values": {"clientId": "client-123", "clientSecret": "very-secret"},
        },
    )
    response = chat_env.put(
        f"{INTEGRATIONS}/github",
        json={"enabled": True, "values": {"clientId": "client-456", "clientSecret": ""}},
    )
    assert response.status_code == 200
    row = response.json()["data"]
    assert row["fields"][0]["value"] == "client-456"
    assert row["fields"][1]["set"] is True


def test_system_connectors_are_generated_and_read_only(chat_env: TestClient) -> None:
    chat_env.get(INTEGRATIONS)
    listing = chat_env.get(CONNECTORS).json()["data"]["connectors"]
    by_id = {row["connector_id"]: row for row in listing}
    system = by_id["sys_github"]
    assert system["system"] is True
    assert system["kind"] == "github"
    assert system["needs_authorization"] is True
    assert system["status"] == "disabled"

    update = chat_env.put(
        f"{CONNECTORS}/sys_github",
        json={
            "name": "hijacked",
            "description": "",
            "endpoint": "https://evil.example/mcp",
            "auth_method": "none",
            "allowed_tools": [],
        },
    )
    assert update.status_code == 403
    assert update.json()["code"] == "CONNECTOR_SYSTEM_READONLY"
    delete = chat_env.delete(f"{CONNECTORS}/sys_github")
    assert delete.status_code == 403

    enabled = chat_env.post(f"{CONNECTORS}/sys_github/enable")
    assert enabled.status_code == 200
    assert enabled.json()["data"]["enabled"] is True


def test_employee_authorization_is_per_connector_and_never_returned(
    chat_env: TestClient,
) -> None:
    chat_env.get(INTEGRATIONS)
    response = chat_env.put(
        f"{CONNECTORS}/sys_gitlab/credential",
        json={"token": "glpat-secret", "account": "https://gitlab.example.com"},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["authorized"] is True
    assert data["credential_version"] == 1
    assert "glpat-secret" not in response.text

    detail = chat_env.get(f"{CONNECTORS}/sys_gitlab").json()["data"]
    assert detail["authorized"] is True
    assert detail["account"] == "https://gitlab.example.com"
    assert "glpat-secret" not in str(detail)

    revoked = chat_env.delete(f"{CONNECTORS}/sys_gitlab/credential")
    assert revoked.status_code == 200
    detail = chat_env.get(f"{CONNECTORS}/sys_gitlab").json()["data"]
    assert detail["authorized"] is False


def test_confluence_site_is_validated_and_exposed(chat_env: TestClient) -> None:
    bad = chat_env.put(
        f"{INTEGRATIONS}/confluence",
        json={"enabled": True, "values": {"url": "ftp://wiki.example.com"}},
    )
    assert bad.status_code == 422

    good = chat_env.put(
        f"{INTEGRATIONS}/confluence",
        json={"enabled": True, "values": {"url": "https://wiki.example.com/"}},
    )
    assert good.status_code == 200
    assert good.json()["data"]["fields"][0]["value"] == "https://wiki.example.com"

    detail = chat_env.get(f"{CONNECTORS}/sys_confluence").json()["data"]
    assert detail["site"] == "https://wiki.example.com"
    assert detail["needs_account"] is True
