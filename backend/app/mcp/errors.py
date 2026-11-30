from __future__ import annotations

from typing import Any


class DraftError(Exception):
    """A draft request-level failure with a stable error code."""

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


class GrantError(Exception):
    """A grant is missing, expired, revoked or not allowed for the requested tool."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
