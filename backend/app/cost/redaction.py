"""Input-side redaction and bounded cross-chunk buffering.

The rules cover only controlled text fields. They cannot inspect CLI private
files, arbitrary encodings or tool output; callers must state that limitation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SYSTEM_RULE_VERSION = "sensitive-system-1"
DEFAULT_MAX_BUFFER_BYTES = 64 * 1024

_ASSIGNMENT = re.compile(
    r"\b(?:password|passwd|pwd|token|api[_-]?key|secret)\b\s*[:=]\s*[\"']?[^\s\"']{6,}",
    re.IGNORECASE,
)
_PREFIXED = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16})\b"
)


@dataclass(frozen=True)
class RedactionResult:
    hit: bool
    rule_names: tuple[str, ...]
    masked_text: str
    rule_version: str


def redact(text: str | None, *, rule_version: str = SYSTEM_RULE_VERSION) -> RedactionResult:
    """Mask matches without exposing the matched value or a recoverable fragment."""
    value = text or ""
    names: list[str] = []
    masked = _ASSIGNMENT.sub(lambda _: "[REDACTED:ASSIGNMENT]", value)
    if masked != value:
        names.append("ASSIGNMENT")
    second = _PREFIXED.sub(lambda _: "[REDACTED:PREFIXED_KEY]", masked)
    if second != masked:
        names.append("PREFIXED_KEY")
    return RedactionResult(bool(names), tuple(names), second, rule_version)


def safe_detail(value: object, *, rule_version: str = SYSTEM_RULE_VERSION, limit: int = 255) -> str:
    """A log/audit-safe summary: length, rule names and a redacted, bounded preview."""
    text = "" if value is None else str(value)
    result = redact(text, rule_version=rule_version)
    preview = result.masked_text
    if len(preview) > limit:
        preview = preview[:limit] + "…"
    rules = ",".join(result.rule_names) or "none"
    return f"len={len(text)} rules={rules} text={preview}"


class RedactingBuffer:
    """Buffer a logical text segment completely before checking and emitting it.

    SSE fragments never leak a secret split across chunks. A segment that cannot
    fit the bounded buffer is replaced by a placeholder instead of streaming an
    unchecked prefix.
    """

    def __init__(
        self,
        *,
        max_bytes: int = DEFAULT_MAX_BUFFER_BYTES,
        rule_version: str = SYSTEM_RULE_VERSION,
    ) -> None:
        self.max_bytes = max_bytes
        self.rule_version = rule_version
        self._buffer = ""
        self._truncated = False

    def _emit(self, segment: str, truncated: bool) -> str:
        if truncated:
            return "[CONTENT_WITHHELD:too_large]\n"
        result = redact(segment, rule_version=self.rule_version)
        if result.hit:
            rules = ",".join(result.rule_names)
            return f"[CONTENT_WITHHELD:sensitive({rules})]\n"
        return segment + "\n"

    def _enforce_limit(self) -> None:
        encoded = self._buffer.encode("utf-8")
        if len(encoded) <= self.max_bytes:
            return
        self._buffer = encoded[: self.max_bytes].decode("utf-8", errors="ignore")
        self._truncated = True

    def feed(self, chunk: str, *, final: bool = False) -> list[str]:
        self._buffer += chunk
        self._enforce_limit()
        output: list[str] = []
        while "\n" in self._buffer:
            segment, self._buffer = self._buffer.split("\n", 1)
            output.append(self._emit(segment, self._truncated))
            self._truncated = False
            self._enforce_limit()
        if final:
            if self._buffer:
                output.append(self._emit(self._buffer, self._truncated))
                self._buffer = ""
            elif self._truncated:
                output.append("[CONTENT_WITHHELD:too_large]\n")
            self._truncated = False
        return output
