from __future__ import annotations

from typing import Any

# Fixed messages. None may include an upstream body, a key or a cipher text.
_MESSAGES = {
    401: "模型服务认证失败，请检查 API Key",
    403: "没有权限执行该操作",
    404: "模型配置不存在",
    409: "同名模型配置已存在",
    422: "请求参数校验失败",
    502: "模型列表获取失败，请检查地址与 API Key",
}

_CODES = {
    401: "MODEL_UPSTREAM_UNAUTHORIZED",
    403: "MODEL_ADMIN_REQUIRED",
    404: "MODEL_NOT_FOUND",
    409: "MODEL_SOURCE_EXISTS",
    422: "VALIDATION_ERROR",
    502: "MODEL_FETCH_FAILED",
}


class ModelError(Exception):
    """A request-level model configuration failure with a safe, stable message."""

    def __init__(
        self,
        status_code: int,
        code: str | None = None,
        message: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code or _CODES.get(status_code, "MODEL_ERROR"))
        self.status_code = status_code
        self.code = code or _CODES.get(status_code, "MODEL_ERROR")
        self.message = message or _MESSAGES.get(status_code, "模型配置处理失败")
        self.data = data or {}


def model_admin_required() -> ModelError:
    return ModelError(403, "MODEL_ADMIN_REQUIRED", "仅管理员可以修改模型配置")


def source_not_found() -> ModelError:
    return ModelError(404)


def source_exists() -> ModelError:
    return ModelError(409)


# The three-layer API keeps the same safe codes and messages; the legacy
# helpers above remain for callers that still handle the old tables.
def provider_not_found() -> ModelError:
    return source_not_found()


def provider_exists() -> ModelError:
    return source_exists()


def validation_error(message: str) -> ModelError:
    return ModelError(422, "VALIDATION_ERROR", message)


def upstream_unauthorized() -> ModelError:
    return ModelError(401)


def fetch_failed() -> ModelError:
    return ModelError(502)
