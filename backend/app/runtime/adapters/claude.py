from __future__ import annotations

import codecs
import json
import os
from typing import Any

from ..contracts import (
    AdapterCapabilities,
    LaunchSpec,
    ParsedEvent,
    RunRequest,
    Usage,
)
from ..errors import PluginUnavailable, ProtocolFailure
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
        model = self.resolve_model(request.model_id)
        if model:
            args.extend(["--model", model])
        if request.session_ref:
            args.extend(["--resume", request.session_ref])
        env = self._launch_env(model)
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
                "gateway": bool(self.config.claude_base_url),
                "auth_env_key": (
                    self.config.claude_auth_env_key if self.config.claude_base_url else None
                ),
                "requested_model": request.model_id,
                "resolved_model": model,
            },
        )

    def resolve_model(self, requested: str | None) -> str | None:
        logical = requested or self.config.claude_default_model
        if not logical:
            return None
        return self.config.model_aliases.get(logical, logical)

    def _launch_env(self, model: str | None) -> dict[str, str]:
        env = whitelist_env(self.config)
        if self.config.claude_base_url:
            token = os.environ.get(self.config.claude_auth_env_key)
            if not token:
                raise PluginUnavailable(
                    f"gateway token is missing in {self.config.claude_auth_env_key}"
                )
            env["ANTHROPIC_BASE_URL"] = self.config.claude_base_url
            env["ANTHROPIC_AUTH_TOKEN"] = token
            env.pop("ANTHROPIC_API_KEY", None)
        if model:
            env["ANTHROPIC_MODEL"] = model
        return env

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
            if isinstance(record.get("session_id"), str):
                self._session_ref = record["session_id"]
            return []

        if kind == "assistant":
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            return self._text_blocks(content)

        if kind == "stream_event":
            event = record.get("event")
            delta = event.get("delta") if isinstance(event, dict) else None
            if isinstance(delta, dict) and delta.get("type") == "text_delta":
                text = delta.get("text")
                if isinstance(text, str) and text:
                    sample, _ = truncate_display(text, self.config.output_limit_bytes)
                    return [
                        ParsedEvent(kind="output", text=sample, stream="stdout")
                    ]
            return []

        if kind == "result":
            self._result_seen = True
            self._result_error = bool(record.get("is_error", False))
            result = record.get("result")
            self._result_text = None if result is None else str(result)
            if isinstance(record.get("session_id"), str):
                self._session_ref = record["session_id"]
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
            return []

        self.unknown_event(kind, self._run_id)
        return []

    def _text_blocks(self, content: object) -> list[ParsedEvent]:
        if not isinstance(content, list):
            return []
        events: list[ParsedEvent] = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text")
            if isinstance(text, str) and text:
                sample, _ = truncate_display(text, self.config.output_limit_bytes)
                events.append(
                    ParsedEvent(kind="output", text=sample, stream="stdout")
                )
        return events

    @staticmethod
    def _token(value: object, key: str) -> int | None:
        data = value if isinstance(value, dict) else {}
        candidate = data.get(key)
        return candidate if isinstance(candidate, int) and candidate >= 0 else None
