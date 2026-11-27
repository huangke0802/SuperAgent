"""Task API: creation, reads, events, templates, artifacts and review."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.models import Task, utc_now
from sqlalchemy.orm import sessionmaker

from tests.chat_helpers import custom_runtime, engine_of
from tests.task_helpers import (
    TASKS,
    all_events,
    artifacts,
    cancel,
    create,
    detail,
    events,
    idle_worker,
    listing,
    new_task,
    review,
    tasks_service,
    wait_terminal,
)

DELIVER = "deliver"


def _freeze_workers(client: TestClient, monkeypatch) -> None:
    idle_worker(client, 0, monkeypatch)
    idle_worker(client, 1, monkeypatch)


def test_create_list_and_detail(chat_env, monkeypatch) -> None:
    client = chat_env
    _freeze_workers(client, monkeypatch)
    response = new_task(client, title="", acceptance_criteria=[])
    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["status"] == "queued" and data["created_at"].endswith("Z")
    assert data["acceptance_missing"] is True
    task_id = data["task_id"]
    assert task_id

    item = listing(client)[0]
    assert set(item) == {
        "task_id",
        "title",
        "status",
        "stop_requested",
        "created_at",
        "updated_at",
    }
    assert item["task_id"] == task_id and item["status"] == "queued"

    full = detail(client, task_id)
    assert set(full) >= {
        "task_id",
        "title",
        "goal",
        "acceptance_criteria",
        "source_session_id",
        "status",
        "stop_requested",
        "created_at",
        "updated_at",
        "input_template_id",
        "parent_task_id",
        "review_status",
        "reviewer",
        "reviewed_at",
        "review_comment",
        "run",
    }
    assert full["title"] == "实现会员提醒阶梯，并说明规则来源。"[:200]
    assert full["run"] is None and full["review_status"] == "pending"
    assert full["stop_requested"] is False


def test_worker_saves_events_result_and_usage(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", DELIVER)
    custom_runtime(client)
    task_id = create(client)
    final = wait_terminal(client, task_id)
    assert final["status"] == "succeeded", final
    run = final["run"]
    assert run["status"] == "succeeded" and run["started"] is True
    assert run["cli"] == "mock" and run["environment"] == "local"
    assert "Mock 交付说明" in run["result"]
    assert run["error"] is None and run["warnings"] == []
    assert run["usage"]["source"] == "mock-test"
    assert run["usage"]["input_tokens"] == 42 and run["usage"]["output_tokens"] == 8
    assert run["usage"]["cache_read_tokens"] is None
    # Runtime IDs, workspaces and resource references are internal.
    text = json.dumps(final, ensure_ascii=False)
    assert "runtime_run_id" not in text and "workspace" not in text and "pid:" not in text

    saved = all_events(client, task_id)
    assert [item["sequence"] for item in saved] == list(range(1, len(saved) + 1))
    assert [item["type"] for item in saved].count("output") == 2
    assert saved[-1]["type"] == "finished"
    assert "执行完成，待查看结果" in saved[-1]["content"]
    assert sum("正在读取会员提醒规则" in item["content"] for item in saved) == 1
    assert "runtime_id" not in json.dumps(saved)


def test_request_cannot_choose_a_program_a_path_or_a_session(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", DELIVER)
    runtime = custom_runtime(client)
    seen = []
    real = runtime.submit

    async def capture(request):
        seen.append(request)
        return await real(request)

    runtime.submit = capture
    task_id = create(
        client,
        goal="只做测试的目标",
        acceptance_criteria=["一条验收"],
        program="/bin/sh",
        workspace="/tmp/elsewhere",
        env={"SECRET_TOKEN": "leak"},
        session_ref="someone-elses-session",
    )
    wait_terminal(client, task_id)
    assert len(seen) == 1
    request = seen[0]
    assert "只做测试的目标" in request.goal and "一条验收" in request.goal
    assert "/bin/sh" not in request.goal and "/tmp/elsewhere" not in request.goal
    assert "SECRET_TOKEN" not in request.goal
    assert request.session_ref is None
    assert request.workspace == tasks_service(client).cfg.workspace_base / task_id
    assert request.adapter == "mock" and request.environment == "local"


def test_validation_is_explicit(chat_env, monkeypatch) -> None:
    client = chat_env
    _freeze_workers(client, monkeypatch)
    for payload, field in (
        ({"acceptance_criteria": []}, "goal"),
        ({"goal": "  "}, "goal"),
        ({"goal": "x" * (32 * 1024 + 1)}, "goal"),
        ({"goal": "ok", "title": "x" * 201}, "title"),
        ({"goal": "ok", "acceptance_criteria": [3]}, "acceptance_criteria"),
        ({"goal": "ok", "acceptance_criteria": ["x" * 33 * 1024]}, "acceptance_criteria"),
    ):
        response = client.post(f"{TASKS}/tasks", json=payload)
        assert response.status_code == 422, (field, response.text)
        assert response.json()["code"] == "VALIDATION_ERROR"
        assert any(
            item["loc"] and item["loc"][-1] == field
            for item in response.json()["data"]["errors"]
        )

    # A string of criteria is accepted, blank lines are ignored.
    response = new_task(client, acceptance_criteria="第一条\n\n第二条")
    assert response.status_code == 201, response.text
    assert detail(client, response.json()["data"]["task_id"])["acceptance_criteria"] == [
        "第一条",
        "第二条",
    ]


def test_not_found_is_the_same_for_missing_and_foreign(chat_env, monkeypatch) -> None:
    client = chat_env
    _freeze_workers(client, monkeypatch)
    test_session = sessionmaker(bind=engine_of(client), expire_on_commit=False)
    with test_session() as db, db.begin():
        foreign = Task(
            id="f" * 32,
            identity_id="someone-else",
            title="别人的任务",
            goal="private goal",
            acceptance_criteria=[],
            status="queued",
            stop_requested=False,
            timeout_requested=False,
            review_status="pending",
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(foreign)
    for task_id in ("0" * 32, "f" * 32):
        assert client.get(f"{TASKS}/tasks/{task_id}").status_code == 404
        assert client.get(f"{TASKS}/tasks/{task_id}/events").status_code == 404
        assert client.get(f"{TASKS}/tasks/{task_id}/artifacts").status_code == 404
        assert client.post(f"{TASKS}/tasks/{task_id}/cancel", json={}).status_code == 404
        assert review(client, task_id, "accepted").status_code == 404
    own = create(client)
    assert client.get(f"{TASKS}/tasks/{own}/artifacts/{'0' * 32}/content").status_code == 404


def test_associations_are_checked(chat_env, monkeypatch) -> None:
    client = chat_env
    _freeze_workers(client, monkeypatch)
    parent = create(client)
    bad = {
        "source_session_id": "0" * 32,
        "input_template_id": "does_not_exist",
        "parent_task_id": "0" * 32,
    }
    for field, code in (
        ("source_session_id", "SESSION_NOT_FOUND"),
        ("input_template_id", "INPUT_TEMPLATE_NOT_FOUND"),
        ("parent_task_id", "TASK_NOT_FOUND"),
    ):
        response = new_task(client, **{field: bad[field]})
        assert response.status_code == 404, response.text
        assert response.json()["code"] == code
    response = new_task(client, parent_task_id=parent)
    assert response.status_code == 409
    assert response.json()["code"] == "PARENT_TASK_UNFINISHED"
    # Bad template ids are safe 404s too, not paths or validation leaks.
    assert new_task(client, input_template_id="../../etc").status_code == 404


def test_events_cursor_is_bound_to_one_task(chat_env, monkeypatch) -> None:
    client = chat_env
    _freeze_workers(client, monkeypatch)
    a, b = create(client), create(client)
    assert events(client, a) == {"events": [], "next_cursor": None, "last_cursor": None}
    assert client.get(
        f"{TASKS}/tasks/{a}/events", params={"cursor": "!!!"}
    ).status_code == 422
    assert client.get(
        f"{TASKS}/tasks/{a}/events", params={"limit": 101}
    ).status_code == 422
    other_cursor = tasks_service(client)._encode_cursor(b, 1)
    assert client.get(
        f"{TASKS}/tasks/{a}/events", params={"cursor": other_cursor}
    ).status_code == 422
    # A page bound to `a` cannot be spent on `b`.
    own_cursor = tasks_service(client)._encode_cursor(a, 1)
    assert client.get(
        f"{TASKS}/tasks/{b}/events", params={"cursor": own_cursor}
    ).status_code == 422


def test_event_pagination_ends_with_a_null_cursor(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", DELIVER)
    custom_runtime(client)
    task_id = create(client)
    wait_terminal(client, task_id)
    seen: list[int] = []
    cursor = None
    pages = 0
    while True:
        page = events(client, task_id, cursor, 2)
        pages += 1
        seen.extend(item["sequence"] for item in page["events"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert pages < 20
    assert pages > 1 and seen == list(range(1, len(seen) + 1))
    assert [item["sequence"] for item in all_events(client, task_id)] == seen


def test_templates_are_listed_and_selectable(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", DELIVER)
    custom_runtime(client)
    response = client.get(f"{TASKS}/input-templates")
    assert response.status_code == 200, response.text
    templates = response.json()["data"]["templates"]
    assert {"membership-code", "membership-content"} <= {item["id"] for item in templates}
    for item in templates:
        assert set(item) == {"id", "name", "description"}
    task_id = create(client, input_template_id="membership-code")
    wait_terminal(client, task_id)
    assert detail(client, task_id)["input_template_id"] == "membership-code"


def test_delivered_files_are_downloadable_and_previewable(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", DELIVER)
    custom_runtime(client)
    task_id = create(client)
    wait_terminal(client, task_id)
    rows = artifacts(client, task_id)
    assert len(rows) == 3
    for row in rows:
        assert set(row) == {
            "artifact_id",
            "run_id",
            "name",
            "type",
            "size",
            "created_at",
            "download_url",
        }
        assert "workspace" not in json.dumps(row)
        assert row["download_url"].startswith(f"{TASKS}/tasks/{task_id}/artifacts/")
        assert row["size"] > 0
    by_name = {row["name"]: row for row in rows}
    assert by_name["membership_reminder.py"]["type"] == "code"
    assert by_name["会员规则说明.md"]["type"] == "markdown"
    assert by_name["report.html"]["type"] == "html"

    for row in rows:
        response = client.get(row["download_url"])
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/octet-stream")
        assert "attachment" in response.headers["content-disposition"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"] == "sandbox"
    preview = client.get(
        f"{TASKS}/tasks/{task_id}/artifacts/{by_name['会员规则说明.md']['artifact_id']}/preview"
    )
    assert preview.status_code == 200
    assert "会员" in preview.json()["data"]["text"]
    assert preview.json()["data"]["truncated"] is False
    html_preview = client.get(
        f"{TASKS}/tasks/{task_id}/artifacts/{by_name['report.html']['artifact_id']}/preview"
    )
    assert html_preview.status_code == 200
    # HTML is returned as text only, never rendered by the API.
    assert "<html" in html_preview.json()["data"]["text"]


def test_review_before_the_run_ends_is_refused(chat_env, monkeypatch) -> None:
    client = chat_env
    _freeze_workers(client, monkeypatch)
    task_id = create(client)
    response = review(client, task_id, "accepted")
    assert response.status_code == 409
    assert response.json()["code"] == "REVIEW_NOT_ALLOWED"


def test_review_is_independent_of_execution(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", DELIVER)
    custom_runtime(client)
    parent = create(client, title="A")
    wait_terminal(client, parent)
    before = detail(client, parent)
    run_id = before["run"]["run_id"]

    first = review(client, parent, "accepted", "规则来源与代码都齐全")
    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert set(data) == {
        "task_id",
        "review_status",
        "reviewer",
        "reviewed_at",
        "review_comment",
    }
    assert data["review_status"] == "accepted"
    assert data["reviewer"] == settings.chat_identity_id
    assert data["reviewed_at"].endswith("Z")

    again = review(client, parent, "accepted", "不同的说明不应写入")
    assert again.status_code == 200
    assert again.json()["data"]["reviewed_at"] == data["reviewed_at"]
    assert again.json()["data"]["review_comment"] == data["review_comment"]

    changed = review(client, parent, "changes_requested", "需要补充测试记录")
    assert changed.status_code == 200
    assert changed.json()["data"]["review_status"] == "changes_requested"
    assert changed.json()["data"]["review_comment"] == "需要补充测试记录"

    after = detail(client, parent)
    assert after["status"] == "succeeded" and after["run"]["status"] == "succeeded"
    assert after["run"]["run_id"] == run_id  # no re-run, ever

    child = new_task(client, parent_task_id=parent, goal="按审阅意见补充测试")
    assert child.status_code == 201, child.text
    child_id = child.json()["data"]["task_id"]
    assert detail(client, child_id)["parent_task_id"] == parent
    wait_terminal(client, child_id)
    assert detail(client, parent)["run"]["run_id"] == run_id



