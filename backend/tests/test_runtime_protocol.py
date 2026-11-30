from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.core.config import settings
from app.runtime.adapters.base import build_stdin
from app.runtime.adapters.claude import ClaudeAdapter
from app.runtime.adapters.mock import MockAdapter
from app.runtime.config import runtime_config_from_settings
from app.runtime.contracts import ParsedEvent
from app.runtime.errors import ProtocolFailure

FIXTURE = Path(__file__).parent / "fixtures" / "claude_stream.jsonl"
SOURCES = Path(__file__).parent / "fixtures" / "SOURCES.txt"


def config_with(limit: int = 1024 * 1024):
    config = replace(
        runtime_config_from_settings(settings),
        protocol_limit_bytes=limit,
        output_limit_bytes=64 * 1024,
        event_buffer_bytes=1024 * 1024,
    )
    config.validate()
    return config


def feed_chunks(adapter, data: bytes, size: int = 3) -> list[ParsedEvent]:
    events: list[ParsedEvent] = []
    for index in range(0, len(data), size):
        events.extend(adapter.feed("stdout", data[index : index + size]))
    return events


def test_mock_chunked_utf8_and_json_reassembly() -> None:
    adapter = MockAdapter(config_with())
    payload = '{"type":"output","text":"会员规则已解析"}\n'.encode("utf-8")
    events = feed_chunks(adapter, payload, size=2)
    texts = [event.text for event in events if event.kind == "output"]
    assert texts == ["会员规则已解析"]
    result = adapter.finish(0)
    assert result.kind == "error" and result.error_category == "protocol_error"


def test_claude_fixture_maps_success_text_usage_and_session() -> None:
    adapter = ClaudeAdapter(config_with())
    events = feed_chunks(adapter, FIXTURE.read_bytes(), size=5)
    texts = [event.text for event in events if event.kind == "output"]
    assert "正在读取规则。" in texts
    assert "会员规则" in texts
    assert "已分析。" in texts
    finish = adapter.finish(0)
    assert finish.kind == "result"
    assert finish.result_text == "分析完成"
    assert finish.session_ref == "11111111-1111-4111-8111-111111111111"
    assert finish.usage is not None
    assert finish.usage.input_tokens == 100
    assert finish.usage.output_tokens == 20
    assert finish.usage.cache_read_tokens == 10
    assert finish.usage.cache_write_tokens == 5
    assert finish.usage.cost_usd == pytest.approx(0.0123)
    assert finish.usage.source == "claude:result"
    assert finish.usage.cumulative is True
    assert all(event.kind != "error" for event in events)


def test_claude_tool_events_are_redacted_trace_metadata() -> None:
    adapter = ClaudeAdapter(config_with())
    records = [
        {
            "type": "system",
            "subtype": "init",
            "session_id": "session-1",
            "model": "model-1",
        },
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu-1",
                        "name": "Read",
                        "input": {"file_path": "/secret/path", "note": "sensitive value"},
                    }
                ]
            },
            "parent_tool_use_id": None,
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu-1",
                        "content": [{"type": "text", "text": "secret tool output"}],
                        "is_error": False,
                    }
                ]
            },
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "done",
            "session_id": "session-1",
            "usage": {"input_tokens": 10, "output_tokens": 2},
        },
    ]
    payload = ("\n".join(json.dumps(record) for record in records) + "\n").encode("utf-8")
    events = feed_chunks(adapter, payload, size=7)
    assert [event.text for event in events if event.kind == "output"] == []
    traces = [event.trace for event in events if event.kind == "trace"]
    assert [trace["kind"] for trace in traces] == [
        "system.init",
        "tool_use",
        "tool_result",
        "result",
    ]
    assert traces[0]["session_ref"] == "session-1"
    assert traces[0]["model"] == "model-1"
    assert traces[1]["tool_id"] == "toolu-1"
    assert traces[1]["tool_name"] == "Read"
    assert set(traces[1]["input_keys"]) == {"file_path", "note"}
    assert traces[2]["call_tool_id"] == "toolu-1"
    assert traces[2]["output_bytes"] > 0
    assert "content" not in traces[2]
    serialized = json.dumps(traces)
    assert "/secret/path" not in serialized
    assert "sensitive value" not in serialized
    assert "secret tool output" not in serialized
    assert adapter.finish(0).kind == "result"


def test_claude_is_error_fails_even_with_zero_exit() -> None:
    adapter = ClaudeAdapter(config_with())
    data = (
        json.dumps(
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": None,
                "session_id": "22222222-2222-4222-8222-222222222222",
                "total_cost_usd": 0.5,
            }
        )
        + "\n"
    ).encode("utf-8")
    feed_chunks(adapter, data)
    finish = adapter.finish(0)
    assert finish.kind == "error"
    assert finish.error_category == "result_error"


def test_claude_missing_result_is_protocol_error() -> None:
    adapter = ClaudeAdapter(config_with())
    feed_chunks(
        adapter,
        b'{"type":"system","subtype":"init","session_id":"abc"}\n',
    )
    finish = adapter.finish(0)
    assert finish.kind == "error"
    assert finish.error_category == "protocol_error"


def test_claude_missing_optional_usage_fields_stay_null() -> None:
    adapter = ClaudeAdapter(config_with())
    data = (
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "完成",
                "usage": {"input_tokens": 7},
            }
        )
        + "\n"
    ).encode("utf-8")
    feed_chunks(adapter, data)
    finish = adapter.finish(0)
    assert finish.kind == "result" and finish.usage is not None
    assert finish.usage.input_tokens == 7
    assert finish.usage.output_tokens is None
    assert finish.usage.cache_read_tokens is None
    assert finish.usage.cache_write_tokens is None
    assert finish.usage.cost_usd is None


def test_claude_malformed_record_and_record_limit() -> None:
    adapter = ClaudeAdapter(config_with())
    with pytest.raises(ProtocolFailure):
        adapter.feed("stdout", b'{"type": "assistant"\n')

    small = ClaudeAdapter(replace(config_with(), protocol_limit_bytes=64))
    with pytest.raises(ProtocolFailure):
        small.feed("stdout", b"x" * 65)


def test_protocol_limit_applies_per_record_not_per_chunk() -> None:
    from app.runtime.adapters.base import JsonLineDecoder

    decoder = JsonLineDecoder(limit_bytes=20)
    chunk = b'{"a":1}\n{"a":2}\n{"a":3}\n'
    assert len(chunk) > 20
    records = decoder.feed(chunk)
    assert len(records) == 3
    assert decoder.pending_bytes == 0

    single = JsonLineDecoder(limit_bytes=20)
    with pytest.raises(ProtocolFailure):
        single.feed(b'{"a":' + b"1" * 30 + b"}\n")


def test_claude_stderr_is_not_result() -> None:
    adapter = ClaudeAdapter(config_with())
    events = adapter.feed("stderr", "鉴权失败".encode("utf-8"))
    assert events
    assert all(event.kind == "output" and event.stream == "stderr" for event in events)
    assert adapter.finish(1).error_category == "protocol_error"


def test_context_materials_are_appended_to_stdin() -> None:
    stdin = build_stdin("分析规则", ("角色：审阅者", "技能：规则摘要"))
    assert stdin.startswith("分析规则\n")
    assert "[context]角色：审阅者" in stdin
    assert stdin.endswith("[context]技能：规则摘要\n")


def test_claude_fixture_provenance_is_recorded() -> None:
    source = SOURCES.read_text(encoding="utf-8")
    assert "2.1.69" in source
    assert "2026-11-25" in source
    assert "docs.anthropic.com" in source
    assert "不是真实模型输出" in source
