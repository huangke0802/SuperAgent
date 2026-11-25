from __future__ import annotations

import json
import logging
import os
from abc import ABC, abstractmethod
from typing import Any

from ..config import RuntimeConfig
from ..contracts import (
    AdapterCapabilities,
    LaunchSpec,
    ParsedEvent,
    RunRequest,
)
from ..errors import ProtocolFailure

logger = logging.getLogger(__name__)


def truncate_display(text: str, limit: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False
    return raw[:limit].decode("utf-8", "ignore") + "…[truncated]", True


def whitelist_env(config: RuntimeConfig) -> dict[str, str]:
    return {key: os.environ[key] for key in config.allow_env_keys if key in os.environ}


def build_stdin(goal: str, materials: tuple[str, ...]) -> str:
    lines = [goal]
    lines.extend(f"[context]{item}" for item in materials)
    return "\n".join(lines) + "\n"


class JsonLineDecoder:
    """Incremental UTF-8 JSONL decoder with a hard per-record limit."""

    def __init__(self, limit_bytes: int) -> None:
        self._limit = limit_bytes
        self._buffer = bytearray()

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        self._buffer.extend(chunk)
        records: list[dict[str, Any]] = []
        while True:
            index = self._buffer.find(b"\n")
            if index < 0:
                break
            raw = bytes(self._buffer[:index])
            del self._buffer[: index + 1]
            if not raw.strip():
                continue
            if len(raw) > self._limit:
                raise ProtocolFailure("single CLI record exceeds configured limit")
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ProtocolFailure("CLI output is not valid UTF-8") from exc
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ProtocolFailure("CLI output contains malformed JSON") from exc
            if not isinstance(value, dict):
                raise ProtocolFailure("CLI record is not a JSON object")
            records.append(value)
        if len(self._buffer) > self._limit:
            raise ProtocolFailure("single CLI record exceeds configured limit")
        return records

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    def flush(self) -> list[dict[str, Any]]:
        if len(self._buffer) > self._limit:
            self._buffer.clear()
            raise ProtocolFailure("single CLI record exceeds configured limit")
        if not self._buffer.strip():
            self._buffer.clear()
            return []
        try:
            text = bytes(self._buffer).decode("utf-8")
            value = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._buffer.clear()
            raise ProtocolFailure("unterminated CLI record is not valid JSON") from exc
        finally:
            self._buffer.clear()
        if not isinstance(value, dict):
            raise ProtocolFailure("CLI record is not a JSON object")
        return [value]


class AgentAdapter(ABC):
    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self._raw_samples: list[str] = []

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def capabilities(self) -> AdapterCapabilities: ...

    @abstractmethod
    def prepare_launch(
        self,
        request: RunRequest,
        run_id: str,
        environment_name: str,
    ) -> LaunchSpec: ...

    @abstractmethod
    def feed(self, stream: str, chunk: bytes) -> list[ParsedEvent]: ...

    @abstractmethod
    def finish(self, exit_code: int | None) -> ParsedEvent: ...

    def raw_samples(self) -> tuple[str, ...]:
        return tuple(self._raw_samples)

    def record_raw(self, text: str) -> None:
        sample, _ = truncate_display(text, min(2000, self.config.output_limit_bytes))
        if len(self._raw_samples) < 20:
            self._raw_samples.append(sample)

    def unknown_event(self, event_type: object, run_id: str | None = None) -> None:
        logger.debug(
            "unknown CLI event type",
            extra={
                "event_type": str(event_type)[:80] if event_type is not None else None,
                "run_id": run_id,
            },
        )
