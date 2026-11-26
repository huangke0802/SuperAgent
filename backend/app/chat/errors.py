from __future__ import annotations

from typing import Any


class ChatError(Exception):
    """A request-level failure with a stable, safe error code."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.data = data or {}


def session_busy(session_status: str, error: dict[str, Any] | None) -> ChatError:
    """409 for a session that cannot accept a send right now."""
    code, message = {
        "running": ("SESSION_RUNNING", "会话正在生成回复，请等待结束或先停止"),
        "save_failed": ("SESSION_SAVE_FAILED", "上一轮回复保存失败，已暂停发送"),
    }.get(session_status, ("SESSION_BLOCKED", "会话已被阻止，暂不能继续发送"))
    return ChatError(
        409, code, message, {"session_status": session_status, "error": error}
    )
