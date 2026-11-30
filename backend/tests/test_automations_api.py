"""Automation API, firing transaction and overlap handling against the test database."""

from __future__ import annotations

from datetime import datetime

import app.automation.service as automation_module
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db.models import Automation, AutomationRun, Task
from tests.chat_helpers import engine_of
from tests.task_helpers import (
    idle_worker,
    listing,
    on_loop,
    tasks_service,
    use_fake_clock,
)

BASE = "/api/v1/automations"


def service(client: TestClient):
    return client.app.state.automations


def payload(**overrides):
    data = {
        "name": "每日会员反馈摘要",
        "goal": "生成前一日会员反馈摘要，并列出来源。",
        "acceptance_criteria": ["Markdown 交付", "来源可核查"],
        "input_template_id": None,
        "type": "recurring",
        "timezone": "UTC",
        "cron": "0 9 * * *",
    }
    data.update(overrides)
    return data


def freeze(client: TestClient, monkeypatch) -> None:
    idle_worker(client, 0, monkeypatch)
    idle_worker(client, 1, monkeypatch)


def create(client: TestClient, **overrides) -> dict:
    response = client.post(BASE, json=payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def detail(client: TestClient, automation_id: str) -> dict:
    response = client.get(f"{BASE}/{automation_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def runs(client: TestClient, automation_id: str, **params) -> dict:
    response = client.get(f"{BASE}/{automation_id}/runs", params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def fire(client: TestClient) -> int:
    return on_loop(client, service(client).scan_once())


def set_task_status(client: TestClient, task_id: str, status: str) -> None:
    maker = sessionmaker(bind=engine_of(client), expire_on_commit=False)
    with maker() as db, db.begin():
        task = db.scalar(select(Task).where(Task.id == task_id))
        assert task is not None
        task.status = status


def set_owner(client: TestClient, automation_id: str, owner: str) -> None:
    maker = sessionmaker(bind=engine_of(client), expire_on_commit=False)
    with maker() as db, db.begin():
        row = db.scalar(select(Automation).where(Automation.id == automation_id))
        assert row is not None
        row.identity_id = owner


def test_create_preview_enable_disable_and_validation(chat_env, monkeypatch) -> None:
    client = chat_env
    freeze(client, monkeypatch)
    clock = use_fake_clock(client)
    clock.current = datetime(2026, 1, 1, 0, 0)

    created = create(client)
    assert created["revision"] == 1 and created["enabled"] is True
    assert created["overlap_policy"] == "skip"
    assert created["next_run_at"] == "2026-01-01T09:00:00.000000Z"

    preview = client.post(
        f"{BASE}/preview",
        json={"type": "recurring", "timezone": "Asia/Shanghai", "cron": "0 9 * * *"},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["data"]["upcoming"][0]["utc"] == "2026-01-01T01:00:00.000000Z"

    enabled = client.post(f"{BASE}/{created['automation_id']}/enable", json={})
    assert enabled.json()["data"]["revision"] == 1  # repeated enable is a no-op

    disabled = client.post(f"{BASE}/{created['automation_id']}/disable", json={})
    assert disabled.json()["data"]["enabled"] is False
    assert disabled.json()["data"]["next_run_at"] is None
    assert disabled.json()["data"]["revision"] == 2
    again = client.post(f"{BASE}/{created['automation_id']}/disable", json={})
    assert again.json()["data"]["revision"] == 2

    clock.current = datetime(2026, 1, 1, 10, 0)
    enabled = client.post(f"{BASE}/{created['automation_id']}/enable", json={})
    # A recurring plan starts from the enable moment, not from before the pause.
    assert enabled.json()["data"]["next_run_at"] == "2026-01-02T09:00:00.000000Z"
    assert enabled.json()["data"]["revision"] == 3

    edited = client.put(
        f"{BASE}/{created['automation_id']}",
        json=payload(name="新的日报名称"),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["data"]["next_run_at"] == "2026-01-02T09:00:00.000000Z"
    assert edited.json()["data"]["revision"] == 4

    listing_response = client.get(BASE)
    assert listing_response.status_code == 200
    assert listing_response.json()["data"]["automations"][0]["automation_id"] == created["automation_id"]

    for bad in (
        payload(type="once", cron=None, run_at="2020-01-01T00:00:00Z"),
        payload(cron="0 9 L * *"),
        payload(timezone="Not/AZone"),
    ):
        response = client.post(BASE, json=bad)
        assert response.status_code == 422, response.text


def test_once_fires_one_task_and_repeats_nothing(chat_env, monkeypatch) -> None:
    client = chat_env
    freeze(client, monkeypatch)
    clock = use_fake_clock(client)
    clock.current = datetime(2026, 1, 1, 0, 0)

    created = create(
        client,
        type="once",
        cron=None,
        run_at="2026-01-01T00:05:00Z",
        input_template_id="membership-code",
    )
    automation_id = created["automation_id"]
    assert fire(client) == 0

    clock.current = datetime(2026, 1, 1, 0, 5)
    assert fire(client) == 1
    data = detail(client, automation_id)
    assert data["enabled"] is False and data["next_run_at"] is None
    assert len(data["recent_runs"]) == 1
    run = data["recent_runs"][0]
    assert run["result"] == "created" and run["task_id"] and run["task_status"] == "queued"

    task = client.get(f"/api/v1/tasks/{run['task_id']}").json()["data"]
    assert task["goal"] == created["goal"]
    assert task["acceptance_criteria"] == created["acceptance_criteria"]
    assert task["input_template_id"] == "membership-code"

    clock.current = datetime(2026, 1, 2, 0, 0)
    assert fire(client) == 0
    assert len(runs(client, automation_id)["runs"]) == 1
    assert len(listing(client)) == 1


def test_overlap_skip_does_not_use_a_skipped_reference(chat_env, monkeypatch) -> None:
    client = chat_env
    freeze(client, monkeypatch)
    clock = use_fake_clock(client)
    clock.current = datetime(2026, 1, 1, 0, 0)
    created = create(client, cron="* * * * *")
    automation_id = created["automation_id"]

    clock.current = datetime(2026, 1, 1, 0, 1)
    assert fire(client) == 1
    clock.current = datetime(2026, 1, 1, 0, 2)
    assert fire(client) == 0

    page = runs(client, automation_id)
    assert page["runs"][0]["result"] == "skipped"
    assert "尚未结束" in page["runs"][0]["reason"]
    assert page["runs"][1]["result"] == "created"
    assert len(listing(client)) == 1


def test_resolve_interrupted_overlap_is_idempotent(chat_env, monkeypatch) -> None:
    client = chat_env
    freeze(client, monkeypatch)
    clock = use_fake_clock(client)
    clock.current = datetime(2026, 1, 1, 0, 0)
    created = create(client, cron="* * * * *")
    automation_id = created["automation_id"]

    clock.current = datetime(2026, 1, 1, 0, 1)
    assert fire(client) == 1
    original = runs(client, automation_id)["runs"][0]
    task_id = original["task_id"]
    assert task_id

    set_task_status(client, task_id, "interrupted")
    clock.current = datetime(2026, 1, 1, 0, 2)
    assert fire(client) == 0
    assert runs(client, automation_id)["runs"][0]["result"] == "skipped"

    url = f"{BASE}/{automation_id}/runs/{original['run_id']}/resolve-overlap"
    response = client.post(
        url, json={"confirmed_stopped": True, "resolution_note": "已核查旧进程停止"}
    )
    assert response.status_code == 200, response.text
    resolved = response.json()["data"]
    assert resolved["resolved_by"] == settings.chat_identity_id
    assert resolved["resolution_note"] == "已核查旧进程停止"

    repeated = client.post(
        url, json={"confirmed_stopped": True, "resolution_note": "不应覆盖"}
    )
    assert repeated.json()["data"]["resolution_note"] == "已核查旧进程停止"

    clock.current = datetime(2026, 1, 1, 0, 3)
    assert fire(client) == 1
    assert len(listing(client)) == 2


def test_failed_save_rolls_back_the_whole_point(chat_env, monkeypatch) -> None:
    client = chat_env
    freeze(client, monkeypatch)
    clock = use_fake_clock(client)
    clock.current = datetime(2026, 1, 1, 0, 0)
    created = create(client, cron="* * * * *")
    automation_id = created["automation_id"]
    clock.current = datetime(2026, 1, 1, 0, 1)

    original = automation_module.create_run

    def fail(*args, **kwargs):
        raise RuntimeError("database is down with a secret")

    monkeypatch.setattr(automation_module, "create_run", fail)
    assert fire(client) == 0
    assert not runs(client, automation_id)["runs"]
    assert detail(client, automation_id)["next_run_at"] == "2026-01-01T00:01:00.000000Z"
    assert not listing(client)

    monkeypatch.setattr(automation_module, "create_run", original)
    assert fire(client) == 1
    assert len(runs(client, automation_id)["runs"]) == 1
    assert len(listing(client)) == 1


def test_identity_scope_and_cursor_validation(chat_env, monkeypatch) -> None:
    client = chat_env
    freeze(client, monkeypatch)
    created = create(client)

    set_owner(client, created["automation_id"], "someone-else")
    assert client.get(f"{BASE}/{created['automation_id']}").status_code == 404

    created = create(client)
    assert client.get(
        f"{BASE}/{created['automation_id']}/runs", params={"cursor": "not-a-cursor"}
    ).status_code == 422
    assert client.get(
        f"{BASE}/{created['automation_id']}/runs", params={"limit": 101}
    ).status_code == 422

    maker = sessionmaker(bind=engine_of(client), expire_on_commit=False)
    with maker() as db:
        count = db.scalar(select(AutomationRun).where(AutomationRun.automation_id == created["automation_id"]))
        assert count is None
