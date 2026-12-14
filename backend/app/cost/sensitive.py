"""Server-side checks for controlled text entering a model run."""

from __future__ import annotations

from collections.abc import Iterable

from .errors import sensitive_input, sensitive_runtime_input
from .redaction import SYSTEM_RULE_VERSION, redact


def _first_hit(texts: Iterable[str | None]) -> tuple[bool, tuple[str, ...]]:
    names: list[str] = []
    for text in texts:
        result = redact(text)
        if result.hit:
            for name in result.rule_names:
                if name not in names:
                    names.append(name)
    return bool(names), tuple(names)


def check_submitted_text(texts: Iterable[str | None]) -> tuple[bool, tuple[str, ...]]:
    """Reject new user input before persistence or Runtime submission."""
    hit, names = _first_hit(texts)
    if hit:
        raise sensitive_input(SYSTEM_RULE_VERSION)
    return hit, names


def check_runtime_text(texts: Iterable[str | None]) -> tuple[bool, tuple[str, ...]]:
    """Block a run when already-saved input becomes unsafe at assembly time."""
    hit, names = _first_hit(texts)
    if hit:
        raise sensitive_runtime_input(SYSTEM_RULE_VERSION)
    return hit, names
