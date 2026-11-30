from __future__ import annotations

import json

import httpx
import pytest

from app.models import client as model_client
from app.models.errors import ModelError

PUBLIC_URL = "https://models.example.com/v1/models"
UPSTREAM_ERROR_BODY = "sk-secret-from-upstream should never be returned"


@pytest.fixture(autouse=True)
def public_dns(monkeypatch) -> None:
    monkeypatch.setattr(
        model_client, "resolve_host", lambda host, port: ["93.184.216.34"]
    )


def use_transport(monkeypatch, handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def factory(*, transport=None, timeout=None) -> httpx.Client:
        def wrapped(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        return httpx.Client(
            transport=httpx.MockTransport(wrapped), timeout=5, follow_redirects=False
        )

    monkeypatch.setattr(model_client, "build_client", factory)
    return seen


def test_fetch_parses_openai_models_and_deduplicates(monkeypatch) -> None:
    payload = {
        "data": [
            {
                "id": "b-model",
                "owned_by": "provider-b",
                "context_length": 128000,
                "supports_reasoning": True,
            },
            {"id": "a-model", "owned_by": "provider-a"},
            {"id": "a-model"},
            {"id": 42},
        ]
    }
    seen = use_transport(
        monkeypatch,
        lambda request: httpx.Response(200, json=payload),
    )

    models = model_client.fetch_model_list(PUBLIC_URL, "sk-test-key")

    assert [item["id"] for item in models] == ["a-model", "b-model"]
    assert models[1]["name"] == "b-model"
    assert models[1]["description"] == "owned_by: provider-b"
    assert models[1]["context_length"] == 128000
    assert models[1]["supports_reasoning"] is True
    assert models[0]["context_length"] is None
    assert models[0]["supports_reasoning"] is None
    assert all(item["available"] is True and item["checked_at"] for item in models)
    assert len(seen) == 1
    assert seen[0].headers["Authorization"] == "Bearer sk-test-key"
    assert seen[0].url == PUBLIC_URL


def test_fetch_accepts_models_key(monkeypatch) -> None:
    payload = {"models": [{"id": "m1", "name": "Model One"}]}
    use_transport(monkeypatch, lambda request: httpx.Response(200, json=payload))
    models = model_client.fetch_model_list(PUBLIC_URL, "key")
    assert models[0]["name"] == "Model One"


def test_401_uses_safe_message(monkeypatch) -> None:
    use_transport(
        monkeypatch,
        lambda request: httpx.Response(401, text=UPSTREAM_ERROR_BODY),
    )
    with pytest.raises(ModelError) as exc:
        model_client.fetch_model_list(PUBLIC_URL, "bad-key")
    assert exc.value.status_code == 401
    assert "sk-secret-from-upstream" not in exc.value.message


def test_malformed_json_uses_safe_message(monkeypatch) -> None:
    use_transport(
        monkeypatch,
        lambda request: httpx.Response(200, text=UPSTREAM_ERROR_BODY),
    )
    with pytest.raises(ModelError) as exc:
        model_client.fetch_model_list(PUBLIC_URL, "key")
    assert exc.value.status_code == 502
    assert "sk-secret-from-upstream" not in exc.value.message
    assert exc.value.message == "模型列表获取失败，请检查地址与 API Key"


def test_oversized_response_is_rejected(monkeypatch) -> None:
    use_transport(
        monkeypatch,
        lambda request: httpx.Response(200, text=json.dumps({"data": [{"id": "x" * 100}]})),
    )
    with pytest.raises(ModelError) as exc:
        model_client.fetch_model_list(PUBLIC_URL, "key", max_bytes=32)
    assert exc.value.status_code == 502


def test_private_address_is_rejected_before_request(monkeypatch) -> None:
    seen = use_transport(
        monkeypatch,
        lambda request: httpx.Response(200, json={"data": [{"id": "leak"}]}),
    )
    monkeypatch.setattr(
        model_client, "resolve_host", lambda host, port: ["127.0.0.1"]
    )
    with pytest.raises(ModelError) as exc:
        model_client.fetch_model_list("https://private.example.com/models", "key")
    assert exc.value.status_code == 422
    assert seen == []
