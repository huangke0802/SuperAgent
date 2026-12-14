"""Shared collaboration errors and request rules."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import Request

from ..auth.errors import auth_required
from ..authz.guard import Principal, principal_from_auth_data
from ..db.models import RequestIdempotency


class CollabError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.data = data or {}


def invalid(loc: str | list[str], message: str = "请求参数不正确") -> CollabError:
    return CollabError(
        422,
        "VALIDATION_ERROR",
        message,
        {"errors": [{"loc": [loc] if isinstance(loc, str) else loc, "type": "invalid"}]},
    )


def not_found(kind: str = "资源") -> CollabError:
    return CollabError(404, "RESOURCE_NOT_FOUND", f"{kind}不存在或无权访问")


def conflict(code: str, message: str) -> CollabError:
    return CollabError(409, code.upper(), message)


def forbidden(message: str = "当前账号无权执行该操作") -> CollabError:
    return CollabError(403, "PERMISSION_DENIED", message)


def principal_for(request: Request) -> Principal:
    data = getattr(request.state, "auth_data", None)
    if not isinstance(data, dict):
        raise auth_required()
    return principal_from_auth_data(data)


def body_object(payload: object, allowed: set[str], required: set[str] = frozenset()) -> dict[str, Any]:
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise invalid("body")
    unknown = set(payload) - allowed
    if unknown:
        raise invalid(sorted(unknown), "请求包含未知字段")
    missing = required - set(payload)
    if missing:
        raise invalid(sorted(missing), "请求缺少必要字段")
    return dict(payload)


def read_request_id(payload: dict[str, Any]) -> str | None:
    value = payload.get("request_id")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise invalid("request_id")
    return value.strip()


def iso_tz(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.isoformat(timespec="microseconds") + "Z"
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def is_expired(value: datetime | None, now: datetime) -> bool:
    """SQLite drops tzinfo; compare in the same naive/aware mode as stored."""
    if value is None:
        return False
    if value.tzinfo is None:
        return value <= now.replace(tzinfo=None)
    return value.astimezone(timezone.utc) <= now.astimezone(timezone.utc)


def content_hash(payload: dict[str, Any]) -> str:
    canonical = {key: value for key, value in payload.items() if key != "request_id"}
    raw = json.dumps(canonical, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def idempotent(
    db,
    *,
    principal: Principal,
    scope: str,
    payload: dict[str, Any],
    produce: Callable[[], dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """Replay one write key. Same key + different content is a conflict."""
    request_id = read_request_id(payload)
    if not request_id:
        return produce()
    digest = content_hash(payload)
    key = db.scalar(
        select_idempotency(principal.company_id, principal.user_id, scope, request_id)
    )
    if key is not None:
        if key.content_hash != digest:
            raise conflict("request_id_conflict", "相同 request_id 重用了不同内容")
        response = dict(key.response)
        response["reused"] = True
        return response
    response = produce()
    db.add(
        RequestIdempotency(
            id=new_id(),
            company_id=principal.company_id,
            actor_id=principal.user_id,
            scope=scope,
            request_id=request_id,
            content_hash=digest,
            response={key: value for key, value in response.items() if key != "reused"},
            created_at=now,
        )
    )
    db.flush()
    return response


def select_idempotency(company_id: str, actor_id: str, scope: str, request_id: str):  # noqa: ANN201
    from sqlalchemy import select

    return select(RequestIdempotency).where(
        RequestIdempotency.company_id == company_id,
        RequestIdempotency.actor_id == actor_id,
        RequestIdempotency.scope == scope,
        RequestIdempotency.request_id == request_id,
    )


def new_id() -> str:
    from ..db.ids import new_id as _new_id

    return _new_id()


def check_version(current: int, expected: object) -> None:
    if expected is None:
        return
    if not isinstance(expected, int) or isinstance(expected, bool) or expected != current:
        raise conflict("version_conflict", "资源版本已变化，请刷新后重试")


def text_field(value: object, loc: str, *, min_len: int, max_len: int, required: bool = True) -> str | None:
    if value is None:
        if required:
            raise invalid(loc)
        return None
    if not isinstance(value, str):
        raise invalid(loc)
    item = value.strip()
    if len(item) < min_len or len(item) > max_len:
        raise invalid(loc)
    return item
