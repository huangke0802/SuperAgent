"""Data contracts for the one admission gate used by every CLI-backed run.

The request carries a trusted principal supplied by the server. It never
accepts an owner, company or attributing user from a client payload.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from ..authz.guard import Principal


class RunKind(str, Enum):
    CHAT = "chat"
    TASK = "task"
    INBOX_ANALYSIS = "inbox_analysis"
    INBOX_ADVANCEMENT = "inbox_advancement"


CHAT_RESERVATION_TOKENS = 4000
TASK_RESERVATION_TOKENS = 20000
INBOX_ANALYSIS_RESERVATION_TOKENS = 4000
INBOX_ADVANCEMENT_RESERVATION_TOKENS = 4000

DEFAULT_RESERVATION_TOKENS: dict[RunKind, int] = {
    RunKind.CHAT: CHAT_RESERVATION_TOKENS,
    RunKind.TASK: TASK_RESERVATION_TOKENS,
    RunKind.INBOX_ANALYSIS: INBOX_ANALYSIS_RESERVATION_TOKENS,
    RunKind.INBOX_ADVANCEMENT: INBOX_ADVANCEMENT_RESERVATION_TOKENS,
}


@dataclass(frozen=True)
class AdmissionRequest:
    """One run's admission inputs, all identified by trusted server data."""

    principal: Principal
    run_kind: RunKind
    platform_run_id: str
    text: str | None = None
    task_type: str | None = None
    amount: int | None = None
    requested_model: str | None = None
    session_binding: str | None = None
    data_scope: str = "company"
    request_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.run_kind, RunKind):
            object.__setattr__(self, "run_kind", RunKind(self.run_kind))
        if not self.task_type:
            object.__setattr__(self, "task_type", self.run_kind.value)
        if self.amount is None:
            object.__setattr__(self, "amount", DEFAULT_RESERVATION_TOKENS[self.run_kind])


@dataclass(frozen=True)
class AdmissionDecision:
    """The route and reservation a run was admitted with, if any."""

    route: dict[str, Any] | None = None
    reservation: dict[str, Any] | None = None
    blocked_reason: str | None = None
    disabled: bool = False

    @property
    def admitted(self) -> bool:
        return self.reservation is not None


class AdmissionBlocked(Exception):
    """A stable, safe failure raised before a run is handed to the Runtime."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 422,
        blocked_reason: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.blocked_reason = blocked_reason or code.lower()
        self.data = data or {}
