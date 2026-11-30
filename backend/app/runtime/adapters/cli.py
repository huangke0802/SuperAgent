from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

from ...models.presets import cli_seed
from ..contracts import (
    AdapterCapabilities,
    LaunchSpec,
    ParsedEvent,
    RunRequest,
)
from .base import whitelist_env
from .claude import ClaudeAdapter


def runtime_config_home(workspace: Path, config_home: Path | None, environment: str) -> Path | None:
    """Translate a host-side session home into the container workspace path."""
    if config_home is None:
        return None
    try:
        relative = config_home.relative_to(workspace)
    except ValueError:
        return config_home
    return Path("/workspace") / relative if environment == "docker" else config_home


def engine_program(cli_key: str) -> str:
    """Program from cli_engines when available, with a deterministic fallback."""
    try:
        from ...db import session as db_session
        from ...models import storage

        with db_session.SessionLocal() as db:
            row = storage.get_engine(db, cli_key)
            if row is not None and row.active:
                return row.program
    except Exception:  # noqa: BLE001 - no DB in unit tests; seed values are authoritative
        pass
    seed = cli_seed(cli_key)
    return seed.program if seed else cli_key


def _capabilities(cli_key: str, *, structured: bool) -> AdapterCapabilities:
    seed = cli_seed(cli_key)
    return AdapterCapabilities(
        name=cli_key,
        supports_model_id=cli_key in {"claude", "qwen", "qoder"},
        supports_session_resume=bool(seed and seed.supports_resume),
        supports_config_injection=True,
        supports_context_materials=True,
        reports_usage=structured,
    )


class CliAdapter(ClaudeAdapter):
    """Headless launcher for JSONL CLIs: Claude, Qwen Code and Qoder CN."""

    def __init__(self, config, cli_key: str = "claude") -> None:  # noqa: ANN001
        super().__init__(config)
        self._cli_key = cli_key

    @property
    def name(self) -> str:
        return self._cli_key

    @property
    def capabilities(self) -> AdapterCapabilities:
        return _capabilities(self._cli_key, structured=True)

    def prepare_launch(
        self,
        request: RunRequest,
        run_id: str,
        environment_name: str,
    ) -> LaunchSpec:
        cli_key = request.cli_key or self._cli_key
        seed = cli_seed(cli_key)
        if seed is None:
            raise ValueError("unknown CLI engine")
        self._run_id = run_id
        args = list(seed.headless_args)
        if cli_key == "claude":
            args.append(f"--permission-mode={self.config.claude_permission_mode}")
            if self.config.claude_include_partial_messages:
                args.append("--include-partial-messages")
            if self.config.claude_allowed_tools:
                args.extend(["--allowedTools", ",".join(self.config.claude_allowed_tools)])
            if request.model_id:
                args.extend(["--model", request.model_id])
            if request.session_ref:
                args.extend(["--resume", request.session_ref])
        elif cli_key == "qoder" and request.session_ref:
            args.extend(["-r", request.session_ref])
        env = whitelist_env(self.config)
        env.update(request.extra_env)
        config_home = runtime_config_home(request.workspace, request.config_home, environment_name)
        if config_home is not None and seed.config_home_env:
            env[seed.config_home_env] = str(config_home)
        return LaunchSpec(
            cli_id=cli_key,
            program=engine_program(cli_key),
            args=tuple(args),
            stdin=self._stdin(request),
            workspace=request.workspace,
            env=env,
            timeout_seconds=request.timeout_seconds,
            permission_policy={
                "source": "cli_engine",
                "cli_key": cli_key,
                "config_home": str(config_home) if config_home else None,
                "provider_env_ref": request.provider_env_ref,
                "network": "managed_by_environment",
            },
        )

    def _stdin(self, request: RunRequest) -> str:
        lines = [request.goal]
        lines.extend(f"[context]{item}" for item in request.context_materials)
        return "\n".join(lines) + "\n"

    def _handle_record(self, record: dict[str, Any]) -> list[ParsedEvent]:
        kind = record.get("type")
        if kind in {"result", "final"} and "result" not in record and "is_error" not in record:
            text = record.get("text") or record.get("response") or record.get("content")
            if isinstance(text, str):
                record = dict(record)
                record["type"] = "result"
                record["result"] = text
        return super()._handle_record(record)


class TextCliAdapter(CliAdapter):
    """Line-oriented launcher for Kimi Code and ZCode."""

    def __init__(self, config, cli_key: str) -> None:  # noqa: ANN001
        ClaudeAdapter.__init__(self, config)
        self._cli_key = cli_key
        self._lines: list[str] = []

    @property
    def capabilities(self) -> AdapterCapabilities:
        return _capabilities(self._cli_key, structured=False)

    def prepare_launch(
        self,
        request: RunRequest,
        run_id: str,
        environment_name: str,
    ) -> LaunchSpec:
        cli_key = request.cli_key or self._cli_key
        seed = cli_seed(cli_key)
        if seed is None:
            raise ValueError("unknown CLI engine")
        self._run_id = run_id
        args = list(seed.headless_args)
        if cli_key == "kimi" and request.session_ref:
            args.extend(["-c", request.session_ref])
        env = whitelist_env(self.config)
        env.update(request.extra_env)
        config_home = runtime_config_home(request.workspace, request.config_home, environment_name)
        if config_home is not None and seed.config_home_env:
            env[seed.config_home_env] = str(config_home)
        if cli_key == "zcode":
            # ZCode requires the prompt as an argument. Only user text goes on
            # the command line; the API Key is injected via env-file/config.
            args = ["--prompt", request.goal[: self.config.output_limit_bytes], "--mode", "yolo"]
        stdin = "" if cli_key == "zcode" else self._stdin(request)
        return LaunchSpec(
            cli_id=cli_key,
            program=engine_program(cli_key),
            args=tuple(args),
            stdin=stdin,
            workspace=request.workspace,
            env=env,
            timeout_seconds=request.timeout_seconds,
            permission_policy={
                "source": "cli_engine",
                "cli_key": cli_key,
                "config_home": str(config_home) if config_home else None,
                "provider_env_ref": request.provider_env_ref,
                "network": "managed_by_environment",
            },
        )

    def feed(self, stream: str, chunk: bytes) -> list[ParsedEvent]:
        text = chunk.decode("utf-8", "replace")
        if not text:
            return []
        events: list[ParsedEvent] = []
        for line in text.splitlines():
            if not line.strip():
                continue
            if stream == "stdout":
                self._lines.append(line)
            events.append(
                ParsedEvent(kind="output", text=line[: self.config.output_limit_bytes], stream=stream)
            )
        return events

    def finish(self, exit_code: int | None) -> ParsedEvent:
        if exit_code not in (0, None):
            return ParsedEvent(
                kind="error",
                error_category="exit_code",
                error_message=f"{self._cli_key} CLI exited with {exit_code}",
            )
        text = "\n".join(self._lines).strip()
        if not text:
            return ParsedEvent(
                kind="error",
                error_category="protocol_error",
                error_message=f"{self._cli_key} CLI did not emit output",
            )
        return ParsedEvent(kind="result", result_text=text)


QwenAdapter = partial(CliAdapter, cli_key="qwen")
QoderAdapter = partial(CliAdapter, cli_key="qoder")
KimiAdapter = partial(TextCliAdapter, cli_key="kimi")
ZCodeAdapter = partial(TextCliAdapter, cli_key="zcode")
ClaudeCliAdapter = partial(CliAdapter, cli_key="claude")
