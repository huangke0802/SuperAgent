from __future__ import annotations

from fastapi.testclient import TestClient


def assert_request_id(client: TestClient, response) -> str:
    body = response.json()
    request_id = body.get("request_id")
    assert request_id
    assert response.headers.get("X-Request-ID") == request_id
    return request_id


def test_live_returns_ok(client: TestClient) -> None:
    response = client.get("/api/v1/health/live")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "OK"
    assert body["message"] == "success"
    assert body["data"] == {"status": "alive"}
    assert_request_id(client, response)


def test_ready_when_database_is_available(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "OK"
    assert body["data"] == {"status": "ready", "database": "up"}
    assert_request_id(client, response)


def test_ready_when_database_is_unavailable(
    database_down_client: TestClient,
) -> None:
    response = database_down_client.get("/api/v1/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "DEPENDENCY_UNAVAILABLE"
    assert body["data"] == {"status": "not_ready", "database": "down"}
    assert "secret-password" not in response.text
    assert "sqlalchemy" not in response.text.lower()
    assert_request_id(database_down_client, response)

    live = database_down_client.get("/api/v1/health/live")
    assert live.status_code == 200
    assert live.json()["data"] == {"status": "alive"}
