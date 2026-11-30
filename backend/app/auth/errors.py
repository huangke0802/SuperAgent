from __future__ import annotations

from typing import Any


class AuthError(Exception):
    """A request-level authentication failure with a stable, safe error code."""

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


def invalid_credentials() -> AuthError:
    return AuthError(401, "AUTH_INVALID_CREDENTIALS", "组织、用户名或密码不正确")


def auth_required() -> AuthError:
    return AuthError(401, "AUTH_REQUIRED", "需要登录后访问")


def organization_exists() -> AuthError:
    return AuthError(409, "ORGANIZATION_EXISTS", "组织标识已存在")


def password_change_required() -> AuthError:
    return AuthError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改初始密码再继续")


def invalid_current_password() -> AuthError:
    return AuthError(401, "AUTH_INVALID_CURRENT_PASSWORD", "当前密码不正确")
