from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Literal


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class RunState(str, Enum):
    CREATED = "created"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

    @property
    def is_terminal(self) -> bool:
        return self in {
            RunState.SUCCEEDED,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.TIMED_OUT,
        }


class FinalStatus(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class EventType(str, Enum):
    STARTED = "started"
    OUTPUT = "output"
    USAGE = "usage"
    ERROR = "error"
    TRACE = "trace"
    FINISHED = "finished"


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = None
    source: str | None = None
    cumulative: bool = False
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class RunRequest:
    goal: str
    workspace: Path
    adapter: str
    environment: str
    timeout_seconds: float = 120.0
    session_ref: str | None = None
    model_id: str | None = None
    context_materials: tuple[str, ...] = ()
    request_id: str | None = None
    # Database-backed model configuration. Never logged, never sent by the browser.
    extra_env: dict[str, str] = field(default_factory=dict)
    allowed_model_ids: list[str] | None = None
    # CLI engine resolved from the three-layer model configuration. The browser
    # never supplies any of these fields.
    cli_key: str = "local"
    config_home: Path | None = None
    provider_env_ref: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedEvent:
    kind: Literal["output", "usage", "error", "result", "trace"]
    text: str | None = None
    stream: str | None = None
    usage: Usage | None = None
    error_category: str | None = None
    error_message: str | None = None
    session_ref: str | None = None
    result_text: str | None = None
    is_error: bool = False
    # Structured, redacted trace metadata. Raw tool input/output is never included.
    trace: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RunEvent:
    run_id: str
    sequence: int
    type: EventType
    timestamp: datetime = field(default_factory=utc_now)
    text: str | None = None
    stream: str | None = None
    usage: Usage | None = None
    error_category: str | None = None
    final_status: FinalStatus | None = None
    result_text: str | None = None
    trace: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    status: FinalStatus
    text: str | None
    started_at: datetime | None
    ended_at: datetime
    session_ref: str | None = None
    usage: Usage | None = None
    error_category: str | None = None
    error_message: str | None = None
    resource_id: str | None = None
    cleanup_confirmed: bool = True
    exit_code: int | None = None
    exit_info: str | None = None


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    name: str
    supports_model_id: bool = False
    supports_session_resume: bool = False
    supports_config_injection: bool = False
    supports_context_materials: bool = False
    reports_usage: bool = False


@dataclass(frozen=True, slots=True)
class EnvironmentCapabilities:
    name: str
    requires_external_service: bool = False
    isolation: str = "none"
    supports_session_resume: bool = False
    supports_process_group: bool = False
    supported_operations: tuple[str, ...] = ("start", "stream", "stop", "cleanup")


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    cli_id: str
    program: str
    args: tuple[str, ...]
    stdin: str
    workspace: Path
    env: dict[str, str]
    timeout_seconds: float
    permission_policy: dict[str, Any]
    close_stdin: bool = True


@dataclass(frozen=True, slots=True)
class SelfCheck:
    name: str
    registered: bool
    available: bool
    config_valid: bool
    external_dependency: str
    detail: str
    real_cli_version: str | None = None

    @property
    def ok(self) -> bool:
        return self.registered and self.available and self.config_valid


@dataclass(slots=True)
class ProcessHandle:
    resource_id: str
    raw: Any
    stdout: asyncio.StreamReader | None = None
    stderr: asyncio.StreamReader | None = None
    stdin: asyncio.StreamWriter | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
