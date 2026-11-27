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
