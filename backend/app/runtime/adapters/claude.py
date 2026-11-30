from __future__ import annotations

import codecs
import json
from typing import Any

from ..contracts import (
    AdapterCapabilities,
    LaunchSpec,
    ParsedEvent,
    RunRequest,
    Usage,
)
from ..errors import ProtocolFailure
from .base import AgentAdapter, JsonLineDecoder, build_stdin, truncate_display, whitelist_env


class ClaudeAdapter(AgentAdapter):
    """Parser for Claude Code non-interactive stream-json output.

    Verified against local `claude --version` 2.1.69 `--help` and the field
    names documented at https://docs.anthropic.com/en/docs/claude-code/headless
    (fetched 2026-11-25). No real model run is performed by unit tests.
    """

    capabilities = AdapterCapabilities(
        name="claude",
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
        self._run_id: str | None = None
        self._session_ref: str | None = None
        self._result_text: str | None = None
        self._result_error = False
        self._result_usage: Usage | None = None
        self._result_seen = False
        self._trace_tool_ids: set[str] = set()
        self._trace_tool_results: set[str] = set()

    @property
    def name(self) -> str:
        return "claude"

    def prepare_launch(
        self,
        request: RunRequest,
        run_id: str,
        environment_name: str,
    ) -> LaunchSpec:
        self._run_id = run_id
        args = [
            "-p",
            "--output-format=stream-json",
            "--verbose",
            f"--permission-mode={self.config.claude_permission_mode}",
        ]
        if self.config.claude_include_partial_messages:
            args.append("--include-partial-messages")
        if self.config.claude_allowed_tools:
            args.extend(["--allowedTools", ",".join(self.config.claude_allowed_tools)])
        if request.model_id:
            args.extend(["--model", request.model_id])
        if request.session_ref:
            args.extend(["--resume", request.session_ref])
        env = whitelist_env(self.config)
        # DB-backed configuration wins over process environment variables.
        env.update(request.extra_env)
        return LaunchSpec(
            cli_id="claude",
            program=self.config.claude_program,
            args=tuple(args),
            stdin=build_stdin(request.goal, request.context_materials),
            workspace=request.workspace,
            env=env,
            timeout_seconds=request.timeout_seconds,
            permission_policy={
                "source": "server_config",
                "permission_mode": self.config.claude_permission_mode,
                "allowed_tools": list(self.config.claude_allowed_tools),
                "bypasses_permissions": False,
                "network": "managed_by_environment",
            },
        )

    def feed(self, stream: str, chunk: bytes) -> list[ParsedEvent]:
        if stream == "stderr":
            text = self._stderr_decoder.decode(chunk)
            if not text:
                return []
            sample, _ = truncate_display(text, self.config.output_limit_bytes)
            return [ParsedEvent(kind="output", text=sample, stream="stderr")]
        events: list[ParsedEvent] = []
        for record in self._decoder.feed(chunk):
            events.extend(self._handle_record(record))
        return events

    def finish(self, exit_code: int | None) -> ParsedEvent:
        try:
            pending = self._decoder.flush()
        except ProtocolFailure:
            return ParsedEvent(
                kind="error",
                error_category="protocol_error",
                error_message="unterminated or malformed CLI record at stream end",
            )
        events: list[ParsedEvent] = []
        for record in pending:
            events.extend(self._handle_record(record))

        tail = codecs.getincrementaldecoder("utf-8")("replace").decode(b"", final=True)
        if tail:
            events.append(
                ParsedEvent(
                    kind="output", text=tail, stream="stderr",
                )
            )

        if not self._result_seen:
            return ParsedEvent(
                kind="error",
                error_category="protocol_error",
                error_message="Claude CLI did not emit a result event",
            )
        if self._result_error:
            return ParsedEvent(
                kind="error",
                error_category="result_error",
                error_message="Claude result event reported is_error",
            )
        if exit_code != 0:
            return ParsedEvent(
                kind="error",
                error_category="exit_code",
                error_message=f"Claude CLI exited with {exit_code}",
            )
        return ParsedEvent(
            kind="result",
            result_text=self._result_text,
            session_ref=self._session_ref,
            usage=self._result_usage,
        )

    def _handle_record(self, record: dict[str, Any]) -> list[ParsedEvent]:
        self.record_raw(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        kind = record.get("type")
        if kind == "system" and record.get("subtype") == "init":
            session_ref = self._short(record.get("session_id"), 128)
            if session_ref:
                self._session_ref = session_ref
            trace: dict[str, Any] = {"kind": "system.init"}
            if session_ref:
                trace["session_ref"] = session_ref
            model = self._short(record.get("model"), 120)
            if model:
                trace["model"] = model
            return [ParsedEvent(kind="trace", trace=trace)]

        if kind in {"assistant", "user"}:
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            # Only assistant text is reply output; user records may echo the
            # prompt and must never be displayed as model output.
            return self._content_blocks(content, record.get("parent_tool_use_id"), kind == "assistant")

        if kind == "stream_event":
            event = record.get("event")
            if not isinstance(event, dict):
                return []
            event_type = event.get("type")
            if event_type == "content_block_start":
                block = event.get("content_block")
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    return self._tool_use_event(block)
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    return self._tool_result_event(block)
            if event_type == "content_block_delta":
                delta = event.get("delta")
                if isinstance(delta, dict) and delta.get("type") == "text_delta":
                    text = delta.get("text")
                    if isinstance(text, str) and text:
                        sample, _ = truncate_display(text, self.config.output_limit_bytes)
                        return [
                            ParsedEvent(kind="output", text=sample, stream="stdout")
                        ]
            # input_json_delta and other partial payloads are intentionally ignored:
            # raw tool arguments are never persisted or displayed.
            return []

        if kind == "result":
            self._result_seen = True
            self._result_error = bool(record.get("is_error", False))
            result = record.get("result")
            self._result_text = None if result is None else str(result)
            session_ref = self._short(record.get("session_id"), 128)
            if session_ref:
                self._session_ref = session_ref
            raw_usage = record.get("usage")
            cost = record.get("total_cost_usd")
            self._result_usage = Usage(
                input_tokens=self._token(raw_usage, "input_tokens"),
                output_tokens=self._token(raw_usage, "output_tokens"),
                cache_read_tokens=self._token(raw_usage, "cache_read_input_tokens"),
                cache_write_tokens=self._token(raw_usage, "cache_creation_input_tokens"),
                cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
                source="claude:result",
                cumulative=True,
                notes="client-side estimate reported by Claude result event",
            )
            trace: dict[str, Any] = {
                "kind": "result",
                "is_error": self._result_error,
            }
            if session_ref:
                trace["session_ref"] = session_ref
            duration = record.get("duration_ms")
            if isinstance(duration, int) and duration >= 0:
                trace["duration_ms"] = duration
            for key, value in (
                ("input_tokens", self._result_usage.input_tokens),
                ("output_tokens", self._result_usage.output_tokens),
                ("cache_read_tokens", self._result_usage.cache_read_tokens),
                ("cache_write_tokens", self._result_usage.cache_write_tokens),
            ):
                if value is not None:
                    trace[key] = value
            return [ParsedEvent(kind="trace", trace=trace)]

        self.unknown_event(kind, self._run_id)
        return []

    def _content_blocks(
        self, content: object, parent: object = None, include_text: bool = True
    ) -> list[ParsedEvent]:
        if not isinstance(content, list):
            return []
        events: list[ParsedEvent] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "text" and include_text:
                text = block.get("text")
                if isinstance(text, str) and text:
                    sample, _ = truncate_display(text, self.config.output_limit_bytes)
                    events.append(
                        ParsedEvent(kind="output", text=sample, stream="stdout")
                    )
            elif block_type == "tool_use":
                events.extend(self._tool_use_event(block, parent))
            elif block_type == "tool_result":
                events.extend(self._tool_result_event(block))
        return events

    def _tool_use_event(self, block: dict[str, Any], parent: object = None) -> list[ParsedEvent]:
        tool_id = self._short(block.get("id"), 128)
        if not tool_id or tool_id in self._trace_tool_ids:
            return []
        self._trace_tool_ids.add(tool_id)
        trace: dict[str, Any] = {
            "kind": "tool_use",
            "tool_id": tool_id,
            "tool_phase": "request",
        }
        tool_name = self._short(block.get("name"), 120)
        if tool_name:
            trace["tool_name"] = tool_name
        parent_id = self._short(parent, 128)
        if parent_id:
            trace["parent_tool_use_id"] = parent_id
        keys, size = self._input_shape(block.get("input"))
        if keys:
            trace["input_keys"] = keys
        trace["input_bytes"] = size
        return [ParsedEvent(kind="trace", trace=trace)]

    def _tool_result_event(self, block: dict[str, Any]) -> list[ParsedEvent]:
        tool_id = self._short(
            block.get("tool_use_id") or block.get("tool_call_id"), 128
        )
        if not tool_id or tool_id in self._trace_tool_results:
            return []
        self._trace_tool_results.add(tool_id)
        content = block.get("content")
        if isinstance(content, list):
            size = sum(self._encoded_size(item) for item in content)
            content_types = sorted(
                {
                    str(item.get("type"))
                    for item in content
                    if isinstance(item, dict) and isinstance(item.get("type"), str)
                }
            )[:8]
        else:
            size = self._encoded_size(content)
            content_types = []
        trace: dict[str, Any] = {
            "kind": "tool_result",
            "call_tool_id": tool_id,
            "tool_phase": "result",
            "output_bytes": size,
            "is_error": bool(block.get("is_error", False)),
        }
        if content_types:
            trace["content_types"] = content_types
        return [ParsedEvent(kind="trace", trace=trace)]

    def _input_shape(self, value: object) -> tuple[list[str], int]:
        if not isinstance(value, dict):
            return [], self._encoded_size(value)
        keys = [
            key[:64]
            for key in value
            if isinstance(key, str)
        ][:12]
        return keys, self._encoded_size(value)

    @staticmethod
    def _encoded_size(value: object) -> int:
        if value is None:
            return 0
        try:
            return len(
                json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _short(value: object, limit: int) -> str | None:
        if not isinstance(value, str):
            return None
        text = value.strip()
        return text[:limit] if text else None

    @staticmethod
    def _token(value: object, key: str) -> int | None:
        data = value if isinstance(value, dict) else {}
        candidate = data.get(key)
        return candidate if isinstance(candidate, int) and candidate >= 0 else None
