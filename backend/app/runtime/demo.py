from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from app.core.config import settings

from .config import runtime_config_from_settings
from .contracts import EventType, RunRequest
from .registry import build_manager


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _print(section: str, value: Any) -> None:
    print(f"--- {section} ---")
    print(json.dumps(_jsonable(value), ensure_ascii=False, indent=2))


async def run_demo() -> int:
    config = runtime_config_from_settings(settings)
    manager = build_manager(config)
    workspace = config.workspace_root / "demo"
    workspace.mkdir(parents=True, exist_ok=True)
    request = RunRequest(
        goal="分析会员提醒规则",
        workspace=workspace,
        adapter=config.adapter_name,
        environment=config.environment_name,
        timeout_seconds=config.timeout_seconds,
        request_id=uuid.uuid4().hex,
    )

    try:
        _print("SELF_CHECK", await manager.async_self_check())
        handle = await manager.submit(request)
        _print(
            "REQUEST",
            {
                "run_id": handle.run_id,
                "goal": request.goal,
                "adapter": request.adapter,
                "environment": request.environment,
                "timeout_seconds": request.timeout_seconds,
                "workspace": request.workspace,
            },
        )
        events = []
        async for event in handle.events():
            events.append(event)
            _print("EVENT", event)
        result = await handle.wait()
        _print("RESULT", result)
        spec = handle._launch_spec
        _print(
            "LAUNCH_DESCRIPTION",
            None
            if spec is None
            else {
                "cli_id": spec.cli_id,
                "program": spec.program,
                "args": list(spec.args),
                "stdin_bytes": len(spec.stdin.encode("utf-8")),
                "workspace": spec.workspace,
                "env_names": sorted(spec.env),
                "permission_policy": spec.permission_policy,
                "timeout_seconds": spec.timeout_seconds,
            },
        )
        _print(
            "RAW_CLI_RECORDS",
            [] if handle._adapter is None else list(handle._adapter.raw_samples()),
        )
        _print(
            "EVENT_SEQUENCE",
            {
                "count": len(events),
                "types": [event.type.value for event in events],
                "finished_count": sum(
                    1 for event in events if event.type == EventType.FINISHED
                ),
                "sequences": [event.sequence for event in events],
            },
        )
        handle.release()
        return 0 if result.status.value == "succeeded" else 1
    finally:
        report = await manager.close()
        _print("SHUTDOWN", report)


def main() -> int:
    return asyncio.run(run_demo())


if __name__ == "__main__":
    raise SystemExit(main())
