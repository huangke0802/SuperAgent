from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

SESSION_FILE = ".superagent-mock-session.json"

# `deliver`: the two files a task expects to find in its result directory.
DELIVER_CODE = '''"""Membership reminder tiers. Mock deliverable: test data, not real business code."""


def reminder_tier(streak_days: int) -> str:
    """Which reminder a member gets for a streak, in whole days."""
    if streak_days < 0:
        raise ValueError("streak_days must not be negative")
    if streak_days >= 30:
        return "monthly"
    if streak_days >= 7:
        return "weekly"
    return "daily"
'''
DELIVER_HTML = """<!doctype html>
<html lang="zh"><head><title>会员规则说明（Mock 测试数据）</title></head>
<body><p>测试用 HTML：下载后由浏览器作为附件处理，页面不执行其中的脚本。</p></body></html>
"""

DELIVER_NOTES = """# 会员规则说明（Mock 测试数据）

本文件由测试 CLI 生成，内容不是真实业务规则，仅用于演示文件登记与下载。

## 摘要

- 连续签到按阶梯计算提醒周期，见同目录的 `membership_reminder.py`。
- 规则正文与稳定来源编号需要接入真实资料后再补充。

## 待核对

- [ ] 阶梯阈值与生效时间
- [ ] 断签后的重置规则
"""


def emit(record: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
    sys.stdout.write("\n")
    sys.stdout.flush()


def _external_mcp_servers() -> list[tuple[str, dict[str, object], str | None]]:
    """The external connectors of this run, read from the isolated config.

    The internal `superagent` server is skipped: this scenario proves that the
    external connector was injected and can actually be called.
    """
    import os

    path = Path.cwd() / ".mcp.json"
    if not path.is_file():
        return []
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    servers = content.get("mcpServers") if isinstance(content, dict) else None
    if not isinstance(servers, dict):
        return []
    result: list[tuple[str, dict[str, object], str | None]] = []
    for key, spec in servers.items():
        if key == "superagent" or not isinstance(spec, dict):
            continue
        url = spec.get("url")
        if not isinstance(url, str) or not url:
            continue
        headers = spec.get("headers") if isinstance(spec.get("headers"), dict) else {}
        token: str | None = None
        raw = headers.get("Authorization") if isinstance(headers, dict) else None
        # The config references the token through ${ENV}; no secret is in it.
        if isinstance(raw, str) and "${" in raw:
            start = raw.find("${") + 2
            end = raw.find("}", start)
            if end > start:
                token = os.environ.get(raw[start:end])
        result.append((str(key), spec, token))
    return result


async def _call_external_tools() -> list[dict[str, object]]:
    """Call the read-only tools of the injected connectors over the MCP protocol."""
    import httpx2
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    observed: list[dict[str, object]] = []
    for key, spec, token in _external_mcp_servers():
        url = str(spec.get("url") or "")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with httpx2.AsyncClient(
                headers=headers, timeout=httpx2.Timeout(5.0, read=20.0),
                follow_redirects=False, trust_env=False,
            ) as client:
                async with streamable_http_client(url, http_client=client) as (read, write):
                    async with ClientSession(read, write, read_timeout_seconds=20.0) as session:
                        await session.initialize()
                        found = await session.list_tools()
                        names = {tool.name for tool in found.tools}
                        if "search_documents" in names:
                            result = await session.call_tool(
                                "search_documents", {"keyword": "会员"}
                            )
                            observed.append(
                                {
                                    "connector": key,
                                    "tool": "search_documents",
                                    "content": result.structured_content,
                                }
                            )
                        if "read_document" in names:
                            result = await session.call_tool(
                                "read_document",
                                {"source_id": "course-sample/membership-validity.md"},
                            )
                            observed.append(
                                {
                                    "connector": key,
                                    "tool": "read_document",
                                    "content": result.structured_content,
                                }
                            )
        except Exception as exc:  # noqa: BLE001 - a failed tool must be reported
            observed.append(
                {
                    "connector": key,
                    "tool": "call_failed",
                    "error_category": type(exc).__name__,
                }
            )
    return observed


def main() -> int:
    parser = argparse.ArgumentParser(prog="superagent-mock-cli")
    parser.add_argument("--scenario", default="success")
    parser.add_argument("--session-ref")
    parser.add_argument("--model-id")
    args = parser.parse_args()

    goal = sys.stdin.read()
    fingerprint = hashlib.sha256(goal.encode("utf-8")).hexdigest()[:12]
    session_ref = args.session_ref or f"mock-session-{fingerprint}"

    if args.session_ref:
        path = Path.cwd() / SESSION_FILE
        if not path.is_file():
            emit(
                {
                    "type": "error",
                    "error_category": "session_not_found",
                    "message": "mock test session does not exist",
                }
            )
            return 2

    if args.scenario == "deliver":
        # Writes real files where a task expects its deliverables. Test data only.
        output = Path.cwd() / "output"
        try:
            output.mkdir(parents=True, exist_ok=True)
            (output / "membership_reminder.py").write_text(DELIVER_CODE, encoding="utf-8")
            (output / "会员规则说明.md").write_text(DELIVER_NOTES, encoding="utf-8")
            (output / "report.html").write_text(DELIVER_HTML, encoding="utf-8")
        except OSError:
            pass

    if args.scenario in {"cancel", "timeout", "stall"}:
        emit({"type": "output", "text": "测试运行已进入等待阶段"})
        # `stall` stays silent long enough for the Watchdog timeline in the lesson.
        time.sleep(300 if args.scenario == "stall" else 60)
        return 0

    if args.scenario == "mcp-read":
        # A real MCP protocol call to the injected read-only connector. The
        # result comes from the external server, not from a prepared answer.
        import asyncio

        emit({"type": "output", "text": "正在通过 MCP 协议读取外部资料"})
        observed = asyncio.run(_call_external_tools())
        if not observed:
            emit(
                {
                    "type": "error",
                    "error_category": "connector_not_injected",
                    "message": "本轮没有可用的外部 MCP 连接",
                }
            )
            return 1
        for item in observed:
            if item.get("tool") == "call_failed":
                emit(
                    {
                        "type": "error",
                        "error_category": "mcp_call_failed",
                        "message": f"外部工具调用失败（{item.get('error_category')}）",
                    }
                )
                continue
            text = json.dumps(item.get("content"), ensure_ascii=False)
            emit({"type": "output", "text": f"[{item['connector']}] {item['tool']}: {text}"})
        emit(
            {
                "type": "result",
                "text": f"已通过 MCP 协议读取 {len(observed)} 项外部资料（测试样例）",
                "session_ref": session_ref,
                "is_error": False,
            }
        )
        return 0

    emit({"type": "output", "text": "正在读取会员提醒规则"})
    if args.scenario == "slow":
        time.sleep(0.05)
    emit({"type": "output", "text": "规则摘要：连续签到与阶梯奖励"})
    if args.scenario == "stderr":
        sys.stderr.write("mock stderr: 标准错误不属于最终结果\n")
        sys.stderr.flush()
    if args.scenario == "large":
        emit({"type": "output", "text": "大量的测试输出" * 12000})
    if args.scenario == "flood":
        for index in range(200):
            emit({"type": "output", "text": f"输出 {index:03d} " + "测试" * 40})

    if args.scenario == "nonzero":
        sys.stderr.write("mock stderr: deliberate non-zero exit\n")
        sys.stderr.flush()
        return 3

    usage = {
        "input_tokens": 42,
        "output_tokens": 8,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
    }
    emit({"type": "usage", "source": "mock-test", "usage": usage})
    emit(
        {
            "type": "result",
            "text": (
                "Mock 交付说明（测试数据）：已在 output/ 生成 3 个测试文件"
                if args.scenario == "deliver"
                else f"Mock 分析结果（测试数据）：{session_ref}"
            ),
            "session_ref": session_ref,
            "is_error": False,
            "usage": usage,
            "model_id": args.model_id,
        }
    )
    if not args.session_ref:
        try:
            (Path.cwd() / SESSION_FILE).write_text(
                json.dumps(
                    {
                        "session_ref": session_ref,
                        "source": "mock-test",
                        "goal_fingerprint": fingerprint,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
