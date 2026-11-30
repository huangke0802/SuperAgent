from __future__ import annotations

import ipaddress
import json
import logging
import socket
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..core.config import settings
from .errors import ModelError, fetch_failed, upstream_unauthorized, validation_error

logger = logging.getLogger("superagent.models")
# httpx logs full request URLs at INFO. Model endpoints may carry query
# parameters, so keep that logger quieter than the application's own logs.
logging.getLogger("httpx").setLevel(logging.WARNING)


def resolve_host(host: str, port: int) -> list[str]:
    """Resolve DNS once before connecting. Tests may replace this function."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list({str(info[4][0]) for info in infos})


def validate_model_url(value: str, *, allow_empty: bool = True) -> str:
    """Validate an outbound model endpoint without ever contacting it."""
    url = (value or "").strip()
    if not url:
        if allow_empty:
            return ""
        raise validation_error("模型列表地址不能为空")
    try:
        parsed = urlsplit(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise validation_error("模型地址格式不正确") from None
    if parsed.username or parsed.password:
        raise validation_error("模型地址不能包含账号或密码")
    if parsed.scheme not in {"https", "http"}:
        raise validation_error("模型地址必须使用 https")
    host = parsed.hostname
    if not host:
        raise validation_error("模型地址缺少主机名")
    loopback_ok = settings.model_allow_localhost_http and host.lower() in {
        "localhost",
        "127.0.0.1",
        "::1",
    }
    if parsed.scheme == "http" and not loopback_ok:
        raise validation_error("模型地址必须使用 https")
    try:
        addresses = resolve_host(host, port)
    except OSError:
        raise validation_error("模型地址无法解析") from None
    if not addresses:
        raise validation_error("模型地址无法解析")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            raise validation_error("模型地址无法解析") from None
        blocked = (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
        if blocked and not loopback_ok:
            raise validation_error("模型地址指向不允许的网络")
    return url


def build_client(
    *, transport: httpx.BaseTransport | None = None, timeout: float | None = None
) -> httpx.Client:
    """The only HTTP client factory used by model discovery."""
    return httpx.Client(
        transport=transport,
        timeout=timeout if timeout is not None else settings.model_fetch_timeout_seconds,
        follow_redirects=False,
    )


def _checked_at() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def parse_models(payload: Any) -> list[dict[str, Any]]:
    """Parse OpenAI-style and `models` lists into bounded, sorted snapshots."""
    if not isinstance(payload, dict):
        raise fetch_failed()
    rows = payload.get("data")
    if not isinstance(rows, list):
        rows = payload.get("models")
    if not isinstance(rows, list):
        raise fetch_failed()
    checked_at = _checked_at()
    seen: set[str] = set()
    models: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_id = row.get("id") or row.get("name")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        model_id = raw_id.strip()[:191]
        if model_id in seen:
            continue
        seen.add(model_id)
        name = row.get("name") if isinstance(row.get("name"), str) else model_id
        description = row.get("description") if isinstance(row.get("description"), str) else ""
        owned_by = row.get("owned_by") if isinstance(row.get("owned_by"), str) else ""
        if not description and owned_by:
            description = f"owned_by: {owned_by}"
        supports = row.get("supports_reasoning")
        models.append(
            {
                "id": model_id,
                "name": name.strip()[:255] or model_id,
                "description": description.strip()[:512],
                "context_length": _positive_int(row.get("context_length")),
                "supports_reasoning": supports if isinstance(supports, bool) else None,
                "available": row.get("available") is not False,
                "checked_at": checked_at,
            }
        )
        if len(models) >= settings.model_catalog_max:
            break
    models.sort(key=lambda item: item["id"])
    return models


def fetch_model_list(
    models_url: str,
    api_key: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float | None = None,
    max_bytes: int | None = None,
) -> list[dict[str, Any]]:
    """Fetch and parse one model list. Only sanitized errors leave this module."""
    validate_model_url(models_url, allow_empty=False)
    limit = max_bytes if max_bytes is not None else settings.model_max_response_bytes
    try:
        with build_client(transport=transport, timeout=timeout) as client:
            with client.stream(
                "GET",
                models_url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                },
            ) as response:
                if response.status_code in {401, 403}:
                    raise upstream_unauthorized()
                if response.status_code != 200:
                    raise fetch_failed()
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > limit:
                        raise fetch_failed()
                    chunks.append(chunk)
    except ModelError:
        raise
    except Exception as exc:  # noqa: BLE001 - never echo upstream data or keys
        logger.warning(
            "model list request failed",
            extra={"event_type": "model_fetch", "error_type": type(exc).__name__},
        )
        raise fetch_failed() from None
    try:
        payload = json.loads(b"".join(chunks))
    except (UnicodeError, ValueError):
        raise fetch_failed() from None
    return parse_models(payload)
