from __future__ import annotations

from types import SimpleNamespace

from app.cost.usage_math import baseline_delta, normalize_tokens, summarize_tokens


def test_cache_in_input_is_not_added_again() -> None:
    total = SimpleNamespace(
        input_tokens=100,
        output_tokens=40,
        cache_read_tokens=80,
        cache_write_tokens=10,
    )
    result = normalize_tokens(
        total,
        cache_read_in_input=True,
        cache_write_in_input=True,
        reasoning_in_output=True,
    )
    assert (result.input_tokens, result.output_tokens, result.complete) == (100, 40, True)


def test_separate_cache_requires_complete_fields() -> None:
    total = SimpleNamespace(
        input_tokens=100,
        output_tokens=40,
        cache_read_tokens=None,
        cache_write_tokens=10,
    )
    result = normalize_tokens(
        total,
        cache_read_in_input=False,
        cache_write_in_input=True,
        reasoning_in_output=True,
    )
    assert result.complete is False


def test_baseline_missing_or_reset_is_unknown() -> None:
    assert baseline_delta(90, 40) == 50
    assert baseline_delta(90, None) is None
    assert baseline_delta(20, 40) is None


def test_summary_does_not_treat_unknown_as_zero() -> None:
    result = summarize_tokens([10, None, 5])
    assert result["known_total"] == 15
    assert result["unknown_count"] == 1
    assert result["complete"] is False
