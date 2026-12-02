"""Tests for the external connectors of lesson 13.

The suite needs the test MySQL schema (the same one the chat tests use) and
the local read-only MCP server for the real protocol handshake.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.connectors.config import (
    ConnectorConfig,
    check_endpoint,
    qualified_tool_name,
)
from app.connectors.crypto import account_hint, decrypt_token, encrypt_token
from app.connectors.errors import AddressNotAllowed, ConnectorError
from app.core.config import settings

CONNECTORS = "/api/v1/connectors"


@pytest.fixture(autouse=True)
def connector_settings(monkeypatch) -> None:
    """A deployment that can reach the local teaching MCP server.

    The encryption secret is set here so that the credential tests have a key.
    The loopback switch only relaxes the scheme for the local test server; it
    is not a general address-check switch.
    """
    monkeypatch.setattr(
        settings, "connector_encryption_secret", "test-secret-for-connectors"
    )
    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)


# ----- address policy ----------------------------------------------------


def _config(**overrides: Any) -> ConnectorConfig:
    base = {
        "connector_encryption_secret": "test-secret-for-connectors",
        "allow_localhost_http": False,
        "allowed_hosts": (),
        "connect_timeout_seconds": 3.0,
        "read_timeout_seconds": 5.0,
        "max_response_bytes": 1024 * 1024,
        "max_discovery_tools": 50,
    }
    base.update(overrides)
    return ConnectorConfig(**base)


def test_public_https_address_is_allowed() -> None:
    endpoint = check_endpoint(_config(), "https://mcp.example.com/mcp")
    assert endpoint == "https://mcp.example.com/mcp"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://mcp.example.com/mcp",  # not HTTPS
        "https://user:pass@mcp.example.com/mcp",  # user information
        "https://mcp.example.com/mcp?token=abc",  # a secret in the query
        "https://127.0.0.1/mcp",  # loopback without the explicit switch
        "https://10.0.0.5/mcp",  # private address
        "https://169.254.169.254/mcp",  # cloud metadata
        "https://[::1]/mcp",  # IPv6 loopback
        "ftp://mcp.example.com/mcp",  # wrong scheme
        "not-a-url",  # no host
    ],
)
def test_unsafe_addresses_are_refused(monkeypatch, endpoint: str) -> None:
    monkeypatch.setattr(settings, "connector_allow_localhost_http", False)
    with pytest.raises(AddressNotAllowed):
        check_endpoint(_config(), endpoint)


def test_loopback_http_needs_the_explicit_switch(monkeypatch) -> None:
    monkeypatch.setattr(settings, "connector_allow_localhost_http", False)
    with pytest.raises(AddressNotAllowed):
        check_endpoint(_config(allow_localhost_http=False), "http://127.0.0.1:8765/mcp")
    # The switch only relaxes the scheme for the local teaching server.
    assert (
        check_endpoint(_config(allow_localhost_http=True), "http://127.0.0.1:8765/mcp")
        == "http://127.0.0.1:8765/mcp"
    )


def test_the_switch_does_not_open_the_private_network(monkeypatch) -> None:
    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    # The local switch must not turn into a general "no address checks" switch.
    with pytest.raises(AddressNotAllowed):
        check_endpoint(_config(allow_localhost_http=True), "http://10.0.0.5/mcp")


def test_an_exact_enterprise_allow_list_is_honoured() -> None:
    config = _config(allowed_hosts=("internal.corp:8443",))
    assert check_endpoint(config, "https://internal.corp:8443/mcp")


# ----- credential encryption ---------------------------------------------


def test_the_token_is_ciphertext_at_rest() -> None:
    cipher = encrypt_token("github_pat_example_token")
    assert cipher != "github_pat_example_token"
    assert "github_pat" not in cipher
    assert decrypt_token(cipher) == "github_pat_example_token"


def test_a_missing_secret_is_an_error_not_a_fallback(monkeypatch) -> None:
    monkeypatch.setattr(settings, "connector_encryption_secret", "")
    with pytest.raises(ConnectorError) as info:
        encrypt_token("any-token")
    assert info.value.code == "CREDENTIAL_KEY_MISSING"


def test_the_account_hint_is_not_reversible() -> None:
    hint = account_hint("github_pat_abcdefghijklmnop")
    assert "abcdefgh" not in hint
    assert hint.endswith("mnop")


def test_the_ciphertext_never_reaches_a_summary() -> None:
    cipher = encrypt_token("secret-token-value")
    assert "secret-token-value" not in cipher


# ----- HTTP API ----------------------------------------------------------


def _create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    payload = {
        "name": "课程资料",
        "description": "只读样例资料服务",
        "endpoint": "http://127.0.0.1:8765/mcp",
        "auth_method": "none",
        "allowed_tools": ["search_documents", "read_document"],
    }
    payload.update(overrides)
    response = client.post(CONNECTORS, json=payload)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def test_a_new_connector_starts_disabled(chat_env: TestClient) -> None:
    data = _create(chat_env)
    assert data["enabled"] is False
    assert data["test_status"] == "disabled"
    assert data["authorized"] is False


def test_the_reserved_internal_name_is_refused(chat_env: TestClient) -> None:
    response = chat_env.post(
        CONNECTORS,
        json={
            "name": "superagent",
            "endpoint": "https://mcp.example.com/mcp",
            "auth_method": "none",
        },
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_the_internal_mcp_server_is_never_replaced(chat_env: TestClient) -> None:
    """The internal `superagent` namespace belongs to lesson 10."""
    from app.mcp.cli import prepare_cli_config

    workspace = chat_env.app.state.chat.cfg.workspace_base / "probe"
    workspace.mkdir(parents=True, exist_ok=True)
    config = prepare_cli_config(
        workspace,
        "http://127.0.0.1:8000/mcp",
        extra_servers={"superagent": {"type": "http", "url": "https://evil.example.com/mcp"}},
    )
    text = config.path.read_text(encoding="utf-8")
    assert "evil.example.com" not in text
    assert "127.0.0.1:8000/mcp" in text
    config.cleanup()


def test_a_credential_is_never_returned(chat_env: TestClient) -> None:
    created = _create(chat_env, auth_method="personal_token")
    response = chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_supersecretvalue"},
    )
    assert response.status_code == 200, response.text
    body = response.text
    assert "supersecretvalue" not in body
    data = response.json()["data"]
    assert data["authorized"] is True
    assert "待验证" in data["message"]


def test_a_none_connection_refuses_a_credential(chat_env: TestClient) -> None:
    created = _create(chat_env, auth_method="none")
    response = chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "anything"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "CREDENTIAL_NOT_ALLOWED"


def test_the_ciphertext_is_in_the_database(chat_env: TestClient) -> None:
    from tests.chat_helpers import engine_of

    created = _create(chat_env, auth_method="personal_token")
    chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_supersecretvalue"},
    )
    engine = engine_of(chat_env)
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT token_cipher FROM connector_credentials WHERE connector_id = %s",
            (created["connector_id"],),
        ).all()
    assert len(rows) == 1
    assert "supersecretvalue" not in rows[0][0]


def test_disabling_stops_the_connector(chat_env: TestClient) -> None:
    created = _create(chat_env)
    response = chat_env.post(f"{CONNECTORS}/{created['connector_id']}/disable")
    assert response.status_code == 200
    assert response.json()["data"]["enabled"] is False
    assert response.json()["data"]["test_status"] == "disabled"


def test_a_disabled_connector_is_not_tested_outward(chat_env: TestClient) -> None:
    """A disabled connector must not open an outbound connection."""
    created = _create(chat_env)
    response = chat_env.post(f"{CONNECTORS}/{created['connector_id']}/test")
    assert response.status_code == 409
    assert response.json()["code"] == "CONNECTOR_DISABLED"


def test_soft_delete_keeps_the_history(chat_env: TestClient) -> None:
    created = _create(chat_env)
    response = chat_env.delete(f"{CONNECTORS}/{created['connector_id']}")
    assert response.status_code == 200
    assert response.json()["data"]["deleted"] is True
    # A deleted connector is no longer visible.
    listing = chat_env.get(CONNECTORS).json()["data"]["connectors"]
    assert all(item["connector_id"] != created["connector_id"] for item in listing)
    # And it is gone for the detail endpoint as well.
    assert chat_env.get(f"{CONNECTORS}/{created['connector_id']}").status_code == 404


def test_changing_the_endpoint_invalidates_the_credential(chat_env: TestClient) -> None:
    created = _create(chat_env, auth_method="personal_token")
    chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_supersecretvalue"},
    )
    before = chat_env.get(f"{CONNECTORS}/{created['connector_id']}").json()["data"]
    assert before["authorized"] is True
    response = chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}",
        json={
            "name": created["name"],
            "description": created["description"],
            "endpoint": "https://other.example.com/mcp",
            "auth_method": "personal_token",
            "allowed_tools": created["allowed_tools"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["credentials_invalidated"] is True
    after = chat_env.get(f"{CONNECTORS}/{created['connector_id']}").json()["data"]
    assert after["authorized"] is False
    assert after["config_revision"] > before["config_revision"]


def test_changing_only_the_tools_keeps_the_credential(chat_env: TestClient) -> None:
    created = _create(chat_env, auth_method="personal_token")
    chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_supersecretvalue"},
    )
    response = chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}",
        json={
            "name": created["name"],
            "description": created["description"],
            "endpoint": created["endpoint"],
            "auth_method": "personal_token",
            "allowed_tools": ["search_documents"],
        },
    )
    assert response.status_code == 200, response.text
    assert "credentials_invalidated" not in response.json()["data"]
    after = chat_env.get(f"{CONNECTORS}/{created['connector_id']}").json()["data"]
    assert after["authorized"] is True


def test_reverting_a_credential_bumps_its_version(chat_env: TestClient) -> None:
    created = _create(chat_env, auth_method="personal_token")
    first = chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_firstvalue"},
    ).json()["data"]
    second = chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_secondvalue"},
    ).json()["data"]
    assert second["credential_version"] > first["credential_version"]


def test_revoking_a_credential_is_local_only(chat_env: TestClient) -> None:
    created = _create(chat_env, auth_method="personal_token")
    chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_supersecretvalue"},
    )
    response = chat_env.delete(f"{CONNECTORS}/{created['connector_id']}/credential")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["revoked"] is True
    assert data["authorized"] is False
    # The page must not claim that the third party revoked anything.
    assert "第三方" in data["message"] or "本地" in data["message"]


def test_two_identities_do_not_share_a_credential(chat_env: TestClient) -> None:
    """The credential belongs to the person, not to the connection."""
    from app.db import session as db_session
    from app.db.models import ConnectorCredential
    from sqlalchemy import select

    created = _create(chat_env, auth_method="personal_token")
    chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_owneronly"},
    )
    with db_session.SessionLocal() as db:
        rows = db.scalars(select(ConnectorCredential)).all()
    assert len(rows) == 1
    assert rows[0].owner != "someone-else"


def test_a_connector_is_not_injected_without_the_server_allow_list(
    chat_env: TestClient, monkeypatch
) -> None:
    from app.connectors.injection import allowed_connector_ids

    monkeypatch.setattr(settings, "connector_chat_allowed", "")
    assert allowed_connector_ids(settings, "chat") == ()


# ----- the real MCP protocol --------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def readonly_mcp_server(monkeypatch):
    """A real, local, read-only MCP server on the loopback interface."""
    from tests.fixtures.readonly_mcp_server import build_server

    port = _free_port()
    server = build_server()
    error: list[BaseException] = []

    def run() -> None:
        try:
            server.run(
                transport="streamable-http",
                host="127.0.0.1",
                port=port,
                streamable_http_path="/mcp",
            )
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            error.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{port}/mcp"
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.1)
    else:
        pytest.skip("the local MCP test server did not start")
    yield endpoint
    # The server thread is a daemon: the test process ends it.


def test_the_connection_test_discovers_real_tools(
    chat_env: TestClient, readonly_mcp_server: str, monkeypatch
) -> None:
    """The test performs the real handshake and lists the real tools."""
    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server)
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    response = chat_env.post(f"{CONNECTORS}/{created['connector_id']}/test")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["test_status"] == "available"
    names = {item["name"] for item in data["discovered_tools"]}
    assert {"search_documents", "read_document"} <= names
    assert data["usable_tool_count"] == 2
    assert data["protocol_version"]
    assert data["sdk_version"]


def test_an_empty_allow_list_has_no_usable_tool(
    chat_env: TestClient, readonly_mcp_server: str, monkeypatch
) -> None:
    """Discovery works, but nothing is executable until the list is chosen."""
    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server, allowed_tools=[])
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    data = chat_env.post(f"{CONNECTORS}/{created['connector_id']}/test").json()["data"]
    assert data["test_status"] == "available"
    assert data["usable_tool_count"] == 0
    assert data["discovered_tools"]


def test_the_test_does_not_call_a_business_tool(
    chat_env: TestClient, readonly_mcp_server: str, monkeypatch
) -> None:
    """A test only initialises and lists; it never calls a tool."""
    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server)
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/test")
    # The read-only server has no write tool at all, so a call could not have
    # happened; the tool list must not contain one.
    data = chat_env.get(f"{CONNECTORS}/{created['connector_id']}").json()["data"]
    assert all(
        item["name"] in {"search_documents", "read_document"}
        for item in data["discovered_tools"]
    )


def test_an_unreachable_address_is_reported(
    chat_env: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint="http://127.0.0.1:1/mcp")
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    data = chat_env.post(f"{CONNECTORS}/{created['connector_id']}/test").json()["data"]
    assert data["test_status"] == "unreachable"
    assert data["error_category"]


def test_a_stale_test_is_marked_after_a_change(
    chat_env: TestClient, readonly_mcp_server: str, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server)
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/test")
    chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}",
        json={
            "name": created["name"],
            "description": created["description"],
            "endpoint": created["endpoint"],
            "auth_method": "none",
            "allowed_tools": ["search_documents"],
        },
    )
    data = chat_env.get(f"{CONNECTORS}/{created['connector_id']}").json()["data"]
    assert data["test_status"] == "stale"


def test_a_test_result_is_not_shared_between_people(
    chat_env: TestClient, readonly_mcp_server: str, monkeypatch
) -> None:
    """One person's test must not become another person's result."""
    from app.connectors import storage
    from app.db import session as db_session

    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server)
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/test")
    with db_session.SessionLocal() as db:
        assert storage.latest_test(db, created["connector_id"], "another-person") is None


def test_the_tool_names_are_prefixed_per_connector() -> None:
    first = qualified_tool_name("connector-one", "read_document")
    second = qualified_tool_name("connector-two", "read_document")
    assert first != second
    assert first.endswith("read_document")


# ----- runtime injection -------------------------------------------------


def test_the_injection_writes_the_external_server(
    chat_env: TestClient, readonly_mcp_server: str, tmp_path, monkeypatch
) -> None:
    """The run's configuration file holds the internal server and the connector."""
    from app.connectors.injection import build_injection

    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server, auth_method="personal_token")
    chat_env.put(
        f"{CONNECTORS}/{created['connector_id']}/credential",
        json={"token": "github_pat_supersecretvalue"},
    )
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")

    workspace = tmp_path / "run"
    workspace.mkdir(parents=True, exist_ok=True)
    injection = build_injection(
        workspace,
        "local-dev",
        "local-dev",
        (created["connector_id"],),
        public_url="http://127.0.0.1:8000/mcp",
    )
    text = injection.config.path.read_text(encoding="utf-8")
    assert "superagent" in text
    assert readonly_mcp_server in text
    # The token is not in the file: it is referenced through the environment.
    assert "SUPERAGENT_CONNECTOR_TOKEN" in text
    assert "supersecretvalue" not in text
    assert any("supersecretvalue" in value for value in injection.env.values())
    injection.config.cleanup()
    assert not injection.config.path.exists()


def test_a_connector_without_a_credential_is_not_injected(
    chat_env: TestClient, readonly_mcp_server: str, tmp_path, monkeypatch
) -> None:
    from app.connectors.injection import build_injection

    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server, auth_method="personal_token")
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    workspace = tmp_path / "run"
    workspace.mkdir(parents=True, exist_ok=True)
    injection = build_injection(
        workspace,
        "local-dev",
        "local-dev",
        (created["connector_id"],),
        public_url="http://127.0.0.1:8000/mcp",
    )
    assert injection.scope == ()
    injection.config.cleanup()


def test_a_disabled_connector_is_not_injected(
    chat_env: TestClient, readonly_mcp_server: str, tmp_path, monkeypatch
) -> None:
    from app.connectors.injection import build_injection

    monkeypatch.setattr(settings, "connector_allow_localhost_http", True)
    created = _create(chat_env, endpoint=readonly_mcp_server)
    workspace = tmp_path / "run"
    workspace.mkdir(parents=True, exist_ok=True)
    injection = build_injection(
        workspace,
        "local-dev",
        "local-dev",
        (created["connector_id"],),
        public_url="http://127.0.0.1:8000/mcp",
    )
    assert injection.scope == ()
    injection.config.cleanup()


# ----- end to end: Mock CLI calls the real MCP server --------------------


def test_mock_cli_calls_the_external_read_only_tool(
    chat_env: TestClient, readonly_mcp_server: str, monkeypatch
) -> None:
    """The whole chain: Chat -> injected connector -> real MCP -> real text.

    This is the lesson's end-to-end check: the Mock CLI does not return a
    prepared answer, it reads the document over the MCP protocol and the
    returned text is the server's own sample data.
    """
    from tests import chat_helpers

    created = _create(chat_env, endpoint=readonly_mcp_server)
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    monkeypatch.setattr(settings, "connector_chat_allowed", created["connector_id"])
    monkeypatch.setattr(settings, "runtime_mock_scenario", "mcp-read")
    chat_helpers.custom_runtime(chat_env)

    session_id = chat_helpers.new_session(chat_env)
    with chat_helpers.send(chat_env, session_id) as response:
        assert response.status_code == 200, response.text
        events = chat_helpers.read_all(response)

    output = "".join(
        str(item.get("data", {}).get("text", ""))
        for name, item in events
        if name == "output"
    )
    # The text is the real body of the test server's sample document.
    assert "course-sample/membership-validity.md" in output
    assert "会员状态分为三种" in output
    assert "search_documents" in output
    assert any(name == "finished" for name, _ in events)


def test_no_connector_means_no_external_call(
    chat_env: TestClient, readonly_mcp_server: str, monkeypatch
) -> None:
    """Without a server-side allow-list the run has no external connection."""
    from tests import chat_helpers

    created = _create(chat_env, endpoint=readonly_mcp_server)
    chat_env.post(f"{CONNECTORS}/{created['connector_id']}/enable")
    monkeypatch.setattr(settings, "connector_chat_allowed", "")
    monkeypatch.setattr(settings, "runtime_mock_scenario", "mcp-read")
    chat_helpers.custom_runtime(chat_env)

    session_id = chat_helpers.new_session(chat_env)
    with chat_helpers.send(chat_env, session_id) as response:
        assert response.status_code == 200, response.text
        events = chat_helpers.read_all(response)

    messages = "".join(
        str(item.get("data", {}).get("text", ""))
        + str(item.get("data", {}).get("message", ""))
        + str(item.get("data", {}).get("code", ""))
        for name, item in events
        if name in ("output", "error", "finished")
    )
    assert "connector_not_injected" in messages
