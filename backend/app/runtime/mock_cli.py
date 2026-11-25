from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

SESSION_FILE = ".superagent-mock-session.json"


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

    if args.scenario in {"cancel", "timeout"}:
        emit({"type": "output", "text": "测试运行已进入等待阶段"})
        time.sleep(60)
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
            "text": f"Mock 分析结果（测试数据）：{session_ref}",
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
