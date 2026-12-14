"""Token normalization helpers that preserve `unknown` semantics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class NormalizedTokens:
    input_tokens: int | None
    output_tokens: int | None
    complete: bool


def _integer(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (ValueError, TypeError):
        return None
    return number if number >= 0 else None


def normalize_tokens(
    total: Any,
    *,
    cache_read_in_input: bool | None,
    cache_write_in_input: bool | None,
    reasoning_in_output: bool | None,
) -> NormalizedTokens:
    """Derive non-overlapping input/output values from an aggregated total."""
    inputs = _integer(getattr(total, "input_tokens", None))
    outputs = _integer(getattr(total, "output_tokens", None))
    if inputs is None or outputs is None:
        return NormalizedTokens(None, None, False)
    if cache_read_in_input is None or cache_write_in_input is None or reasoning_in_output is None:
        return NormalizedTokens(None, None, False)
    reads = _integer(getattr(total, "cache_read_tokens", None))
    writes = _integer(getattr(total, "cache_write_tokens", None))
    if not cache_read_in_input and reads is None:
        return NormalizedTokens(None, None, False)
    if not cache_write_in_input and writes is None:
        return NormalizedTokens(None, None, False)
    normalized_input = inputs + (0 if cache_read_in_input else reads) + (0 if cache_write_in_input else writes)
    return NormalizedTokens(normalized_input, outputs, True)


def baseline_delta(current: Any, baseline: Any) -> int | None:
    """A trustworthy cumulative difference; missing or reset means unknown."""
    now = _integer(current)
    before = _integer(baseline)
    if now is None or before is None or now < before:
        return None
    return now - before


def summarize_tokens(values: Iterable[int | None]) -> dict[str, Any]:
    known: list[int] = []
    unknown = 0
    for value in values:
        if value is None:
            unknown += 1
        else:
            known.append(value)
    return {
        "known_total": sum(known) if known else None,
        "unknown_count": unknown,
        "complete": unknown == 0,
    }
