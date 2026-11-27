"""Helpers for task tests. Plain functions; the fixtures live in conftest.py."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import utc_now

TASKS = "/api/v1"
TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")


def tasks_service(client: TestClient) -> Any:
    return client.app.state.tasks


def loop_of(client: TestClient):
    """The event loop the app's lifespan runs on."""
    return next(iter(tasks_service(client)._tasks)).get_loop()


def on_loop(client: TestClient, coroutine) -> Any:
    return asyncio.run_coroutine_threadsafe(coroutine, loop_of(client)).result(timeout=10)


def open_gate(client: TestClient, gate) -> None:
    """Set an asyncio.Event from the test thread, safely."""
    loop_of(client).call_soon_threadsafe(gate.set)


def new_task(client: TestClient, **overrides: Any):
    payload = {
        "goal": "实现会员提醒阶梯，并说明规则来源。",
        "acceptance_criteria": ["函数附带文档字符串", "附带一份规则说明文件"],
    }
    payload.update(overrides)
    return client.post(f"{TASKS}/tasks", json=payload)


def create(client: TestClient, **overrides: Any) -> str:
    response = new_task(client, **overrides)
    assert response.status_code == 201, response.text
    return response.json()["data"]["task_id"]


def detail(client: TestClient, task_id: str) -> dict[str, Any]:
    response = client.get(f"{TASKS}/tasks/{task_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def status_of(client: TestClient, task_id: str) -> str:
    return detail(client, task_id)["status"]


def cancel(client: TestClient, task_id: str) -> dict[str, Any]:
    response = client.post(f"{TASKS}/tasks/{task_id}/cancel", json={})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def listing(client: TestClient) -> list[dict[str, Any]]:
    response = client.get(f"{TASKS}/tasks")
    assert response.status_code == 200, response.text
    return response.json()["data"]["tasks"]


def events(client: TestClient, task_id: str, cursor: str | None = None, limit: int | None = None):
    params = {}
    if cursor is not None:
        params["cursor"] = cursor
    if limit is not None:
        params["limit"] = limit
    response = client.get(f"{TASKS}/tasks/{task_id}/events", params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def all_events(client: TestClient, task_id: str, limit: int = 2) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = None
    for _ in range(100):
        page = events(client, task_id, cursor, limit)
        items.extend(page["events"])
        cursor = page["next_cursor"]
        if cursor is None:
            return items
    raise AssertionError("event cursor never ended")


def artifacts(client: TestClient, task_id: str) -> list[dict[str, Any]]:
    response = client.get(f"{TASKS}/tasks/{task_id}/artifacts")
    assert response.status_code == 200, response.text
    return response.json()["data"]["artifacts"]


def review(client: TestClient, task_id: str, status: str, comment: str | None = None):
    payload: dict[str, Any] = {"status": status}
    if comment is not None:
        payload["comment"] = comment
    return client.post(f"{TASKS}/tasks/{task_id}/review", json=payload)


def wait_status(client: TestClient, task_id: str, wanted, timeout: float = 15.0) -> dict[str, Any]:
    wanted = (wanted,) if isinstance(wanted, str) else tuple(wanted)
    deadline = time.time() + timeout
    data: dict[str, Any] = {}
    while time.time() < deadline:
        data = detail(client, task_id)
        if data["status"] in wanted:
            return data
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} is {data.get('status')}, not {wanted}, after {timeout}s")


def wait_terminal(client: TestClient, task_id: str, timeout: float = 15.0) -> dict[str, Any]:
    return wait_status(client, task_id, TERMINAL, timeout)


def until(predicate, timeout: float = 10.0, message: str = "condition") -> Any:
    """Poll a predicate in the test thread until it is truthy."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {message}")


def set_task_cfg(client: TestClient, **fields: Any) -> None:
    """Change limits of the running service, Workers included."""
    service = tasks_service(client)
    service.cfg = replace(service.cfg, **fields)
    for worker in service._workers:
        worker.cfg = replace(worker.cfg, **fields)


def idle_worker(client: TestClient, index: int, monkeypatch) -> None:
    """Keep one Worker from claiming: this emulates concurrency = 1."""
    worker = tasks_service(client)._workers[index]

    async def idle() -> bool:
        await asyncio.Event().wait()
        return False

    monkeypatch.setattr(worker, "_tick", idle)


@dataclass
class FakeClock:
    """A controllable datetime clock shared by the Worker and the Watchdog."""

    current: datetime

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


def use_fake_clock(client: TestClient) -> FakeClock:
    clock = FakeClock(utc_now())
    service = tasks_service(client)
    service.clock = clock
    for worker in service._workers:
        worker.clock = clock
    return clock


def task_row(engine, task_id: str) -> dict[str, Any]:
    from app.db.models import Task

    with engine.connect() as connection:
        return connection.execute(select(Task).where(Task.id == task_id)).mappings().one()


def run_row(engine, task_id: str) -> dict[str, Any]:
    from app.db.models import TaskRun

    with engine.connect() as connection:
        return connection.execute(select(TaskRun).where(TaskRun.task_id == task_id)).mappings().one()


def run_rows(engine) -> list[dict[str, Any]]:
    from app.db.models import TaskRun

    with engine.connect() as connection:
        return [
            dict(row)
            for row in connection.execute(select(TaskRun)).mappings().all()
        ]
