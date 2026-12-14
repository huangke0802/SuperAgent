from __future__ import annotations

import pytest

from app.cost.errors import CostError
from app.cost.redaction import RedactingBuffer, redact, safe_detail
from app.cost.sensitive import check_runtime_text, check_submitted_text

FAKE_ASSIGNMENT = 'api_key = "TEST_TOKEN_abcdefgh"'
FAKE_PREFIXED = "sk-TESTKEY12345678"


def test_assignment_and_prefixed_formats_are_masked() -> None:
    result = redact(f"{FAKE_ASSIGNMENT} {FAKE_PREFIXED}")
    assert result.hit is True
    assert "ASSIGNMENT" in result.rule_names
    assert "PREFIXED_KEY" in result.rule_names
    assert "TEST_TOKEN_abcdefgh" not in result.masked_text
    assert FAKE_PREFIXED not in result.masked_text


def test_case_whitespace_and_newline_variants_are_caught() -> None:
    variants = [
        "PASSWORD=abcdefgh",
        "Api-Key : 'abcdefgh'",
        "token:\n  abcdefgh",
    ]
    for value in variants:
        assert redact(value).hit is True


def test_normal_text_passes() -> None:
    result = redact("请修复会员到期提醒，并按已确认清单 C1 检查。")
    assert result.hit is False
    assert result.masked_text == "请修复会员到期提醒，并按已确认清单 C1 检查。"


def test_submitted_text_is_rejected_before_persistence() -> None:
    with pytest.raises(CostError) as exc:
        check_submitted_text(["目标", FAKE_ASSIGNMENT])
    assert exc.value.code == "SENSITIVE_INPUT"
    assert "TEST_TOKEN_abcdefgh" not in exc.value.message


def test_runtime_text_is_rejected_with_distinct_code() -> None:
    with pytest.raises(CostError) as exc:
        check_runtime_text([FAKE_PREFIXED])
    assert exc.value.code == "SENSITIVE_RUNTIME_INPUT"


def test_safe_detail_never_returns_the_secret() -> None:
    detail = safe_detail(FAKE_ASSIGNMENT)
    assert "TEST_TOKEN_abcdefgh" not in detail
    assert "ASSIGNMENT" in detail


def test_secret_split_across_chunks_is_not_emitted() -> None:
    buffer = RedactingBuffer()
    parts = ["api_", "key = 'TEST", "_TOKEN_abcdefgh'\n"]
    output: list[str] = []
    for part in parts:
        output.extend(buffer.feed(part))
    assert len(output) == 1
    assert "TEST_TOKEN_abcdefgh" not in output[0]
    assert "[CONTENT_WITHHELD:sensitive" in output[0]


def test_over_limit_segment_is_replaced_on_final() -> None:
    buffer = RedactingBuffer(max_bytes=32)
    output = buffer.feed("x" * 100, final=True)
    assert output == ["[CONTENT_WITHHELD:too_large]\n"]
