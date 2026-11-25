from __future__ import annotations

import codecs
import json
import sys
from typing import Any

from app.core.config import PROJECT_ROOT

from ..contracts import (
    AdapterCapabilities,
    LaunchSpec,
    ParsedEvent,
    RunRequest,
    Usage,
)
from .base import AgentAdapter, JsonLineDecoder, build_stdin, truncate_display, whitelist_env


class MockAdapter(AgentAdapter):
    """Test-only CLI adapter. All usage and sessions produced here are mock data."""

    capabilities = AdapterCapabilities(
        name="mock",
        supports_model_id=True,
        supports_session_resume=True,
        supports_config_injection=True,
        supports_context_materials=True,
        reports_usage=True,
    )

    def __init__(self, config) -> None:  # noqa: ANN001
        super().__init__(config)
        self._decoder = JsonLineDecoder(config.protocol_limit_bytes)
        self._stderr_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._result_text: str | None = None
        self._session_ref: str | None = None
        self._result_usage: Usage | None = None
        self._is_error = False
        self._error_category: str | None = None
        self._error_message: str | None = None

    @property
    def name(self) -> str:
        return "mock"

    def prepare_launch(
        self,
        request: RunRequest,
        run_id: str,
        environment_name: str,
    ) -> LaunchSpec:
        program = sys.executable if environment_name == "local" else "python"
        args = ["-m", "app.runtime.mock_cli", "--scenario", self.config.mock_scenario]
        if request.session_ref:
            args.extend(["--session-ref", request.session_ref])
        if request.model_id:
            args.extend(["--model-id", request.model_id])
        env = whitelist_env(self.config)
        env["PYTHONPATH"] = (
            "/app" if environment_name == "docker" else str(PROJECT_ROOT / "backend")
        )
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        return LaunchSpec(
            cli_id="mock",
            program=program,
            args=tuple(args),
            stdin=build_stdin(request.goal, request.context_materials),
            workspace=request.workspace,
            env=env,
            timeout_seconds=request.timeout_seconds,
            permission_policy={
                "source": "server_config",
                "model_id": request.model_id,
                "scenario": self.config.mock_scenario,
                "network": "none" if environment_name == "docker" else "n/a",
            },
        )

    def feed(self, stream: str, chunk: bytes) -> list[ParsedEvent]:
        events: list[ParsedEvent] = []
        if stream == "stderr":
            text = self._stderr_decoder.decode(chunk)
            if text:
                sample, _ = truncate_display(text, self.config.output_limit_bytes)
                events.append(
                    ParsedEvent(kind="output", text=sample, stream="stderr")
                )
            return events

        for record in self._decoder.feed(chunk):
            self.record_raw(
                json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            )
            kind = record.get("type")
            if kind == "output":
                text = str(record.get("text", ""))
                sample, truncated = truncate_display(text, self.config.output_limit_bytes)
                if truncated:
                    events.append(
                        ParsedEvent(
                            kind="error",
                            error_category="display_truncated",
                            error_message="single output event truncated",
                            stream="stdout",
                        )
                    )
                events.append(ParsedEvent(kind="output", text=sample, stream="stdout"))
            elif kind == "usage":
                events.append(
                    ParsedEvent(
                        kind="usage",
                        usage=self._usage_from(record.get("usage", record), "mock-test"),
                    )
                )
            elif kind == "result":
                self._is_error = bool(record.get("is_error", False))
                self._result_text = (
                    None if record.get("text") is None else str(record.get("text"))
                )
                self._session_ref = (
                    None
                    if record.get("session_ref") is None
                    else str(record.get("session_ref"))
                )
                if record.get("usage") is not None:
                    self._result_usage = self._usage_from(
                        record.get("usage"), "mock-test"
                    )
                if self._is_error:
                    self._error_category = str(
                        record.get("error_category", "mock_error")
                    )
            elif kind == "error":
                self._error_category = str(record.get("error_category", "mock_error"))
                self._error_message = str(record.get("message", "mock CLI error"))
                events.append(
                    ParsedEvent(
                        kind="error",
                        error_category=self._error_category,
                        error_message=self._error_message,
                    )
                )
            else:
                self.unknown_event(kind)
        return events

    def finish(self, exit_code: int | None) -> ParsedEvent:
        if self._error_category is not None:
            return ParsedEvent(
                kind="error",
                error_category=self._error_category,
                error_message=self._error_message or "mock CLI reported an error",
            )
        if self._is_error:
            return ParsedEvent(
                kind="error",
                error_category="mock_result_error",
                error_message="mock result reported is_error",
            )
        if exit_code not in (0, None):
            return ParsedEvent(
                kind="error",
                error_category="exit_code",
                error_message=f"mock CLI exited with {exit_code}",
            )
        if self._result_text is None:
            return ParsedEvent(
                kind="error",
                error_category="protocol_error",
                error_message="mock CLI did not emit a result record",
            )
        return ParsedEvent(
            kind="result",
            result_text=self._result_text,
            session_ref=self._session_ref,
            usage=self._result_usage,
        )

    @staticmethod
    def _usage_from(value: Any, source: str) -> Usage:
        data = value if isinstance(value, dict) else {}
        return Usage(
            input_tokens=data.get("input_tokens"),
            output_tokens=data.get("output_tokens"),
            cache_read_tokens=data.get("cache_read_tokens"),
            cache_write_tokens=data.get("cache_write_tokens"),
            cost_usd=None,
            source=source,
            cumulative=True,
            notes="mock test data, not a real model charge",
        )
