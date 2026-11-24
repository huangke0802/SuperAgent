from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient

from app.core.logging import JsonFormatter
from tests.conftest import add_test_routes, build_client


def test_unknown_path_uses_unified_error(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "NOT_FOUND"
    assert body["data"] == {}
    assert response.headers["X-Request-ID"] == body["request_id"]


def test_validation_error_hides_input_values() -> None:
    with build_client(extra_app=add_test_routes) as client:
        response = client.get("/api/v1/test/echo")
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "VALIDATION_ERROR"
        assert response.headers["X-Request-ID"] == body["request_id"]
        assert "errors" in body["data"]
        assert all("input" not in error for error in body["data"]["errors"])


def test_unhandled_exception_returns_internal_error() -> None:
    with build_client(extra_app=add_test_routes) as client:
        response = client.get("/api/v1/test/crash")
        assert response.status_code == 500
        body = response.json()
        assert body["code"] == "INTERNAL_ERROR"
        assert "sensitive crash detail" not in response.text
        assert response.headers["X-Request-ID"] == body["request_id"]


def test_request_log_is_json_with_required_fields(client: TestClient, caplog) -> None:
    with caplog.at_level("INFO", logger="superagent.api"):
        response = client.get("/api/v1/health/live")

    records = [
        record
        for record in caplog.records
        if record.name == "superagent.api" and record.getMessage() == "http request"
    ]
    assert records
    record = records[-1]
    assert record.method == "GET"
    assert record.path == "/api/v1/health/live"
    assert record.status_code == 200
    assert isinstance(record.duration_ms, int)
    assert record.request_id == response.json()["request_id"]

    log_record = logging.LogRecord(
        name="superagent.api",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="http request",
        args=(),
        exc_info=None,
    )
    for key, value in {
        "method": record.method,
        "path": record.path,
        "status_code": record.status_code,
        "duration_ms": record.duration_ms,
        "request_id": record.request_id,
    }.items():
        setattr(log_record, key, value)

    payload = json.loads(JsonFormatter().format(log_record))
    expected = {
        "level": "INFO",
        "service": "superagent-api",
        "method": "GET",
        "path": "/api/v1/health/live",
        "status_code": 200,
        "duration_ms": record.duration_ms,
        "request_id": record.request_id,
    }
    for key, value in expected.items():
        assert payload[key] == value
    assert payload["timestamp"].endswith("Z")
