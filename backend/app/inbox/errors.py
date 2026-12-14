from __future__ import annotations

from typing import Any


class InboxError(Exception):
    """Safe HTTP error for the Inbox API. No raw text, path or stack is included."""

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
        self.data = data


def not_found(kind: str = "对象") -> InboxError:
    return InboxError(404, "INBOX_NOT_FOUND", f"Inbox {kind}不存在或不属于当前员工")


def invalid(message: str = "请求参数不正确", loc: list[str] | None = None) -> InboxError:
    return InboxError(
        422,
        "VALIDATION_ERROR",
        message,
        {"errors": [{"loc": loc or ["body"], "type": "invalid"}]},
    )


def conflict(code: str, message: str) -> InboxError:
    return InboxError(409, code.upper(), message)
