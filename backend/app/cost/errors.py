from __future__ import annotations

from typing import Any


class CostError(Exception):
    """A stable, safe error for cost and governance admission failures."""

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


def sensitive_input(rule_version: str) -> CostError:
    return CostError(
        422,
        "SENSITIVE_INPUT",
        "输入包含不允许提交的凭据格式，请求已拒绝",
        {"rule_version": rule_version},
    )


def sensitive_runtime_input(rule_version: str) -> CostError:
    return CostError(
        422,
        "SENSITIVE_RUNTIME_INPUT",
        "本轮运行输入包含受限凭据格式，运行已阻断",
        {"rule_version": rule_version},
    )
