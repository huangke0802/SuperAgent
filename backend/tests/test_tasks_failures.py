"""Scheduling, cancellation, Watchdog, restart and save-failure behaviour."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

import app.tasks.worker as worker_module
from app.core.config import settings
from app.db.models import Task, TaskRun, utc_now
from app.tasks.storage import claim_task, request_cancel
from tests.chat_helpers import counting, custom_runtime, engine_of
from tests.runtime_fakes import GatedPlugin, SlowStopPlugin, UnconfirmedPlugin
from tests.task_helpers import (
    all_events,
    cancel,
    create,
    detail,
    events,
    idle_worker,
    on_loop,
    open_gate,
    run_row,
    run_rows,
    set_task_cfg,
    status_of,
    task_row,
    tasks_service,
    until,
    use_fake_clock,
    wait_status,
    wait_terminal,
)

WAITING = "cancel"  # emits one output line, then waits to be stopped


def _runs_for(engine, task_ids: list[str]) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        return [
            dict(row)
            for row in connection.execute(
                select(TaskRun).where(TaskRun.task_id.in_(task_ids))
            ).mappings().all()
        ]


def test_three_tasks_queue_run_stop_and_review_in_order(chat_env, monkeypatch) -> None:
    """The combined lesson scenario: concurrency 1, A/B/C, cancel, stop and review."""
    client = chat_env
    idle_worker(client, 1, monkeypatch)
    monkeypatch.setattr(settings, "runtime_mock_scenario", "deliver")
    first_runtime = custom_runtime(client, GatedPlugin)
    first_plugin = first_runtime.test_plugin
    first_calls = counting(first_runtime)

    a = create(client, title="A")
    b = create(client, title="B")
    c = create(client, title="C")
    wait_status(client, a, "running")
    assert status_of(client, b) == "queued" and status_of(client, c) == "queued"
    until(lambda: first_plugin.started.is_set(), message="A started")
    runs = _runs_for(engine_of(client), [a, b, c])
    assert len(runs) == 1 and runs[0]["task_id"] == a
    assert first_calls[0] == 1

    result = cancel(client, c)
    assert result["accepted"] is True and result["status"] == "cancelled"
    assert len(_runs_for(engine_of(client), [a, b, c])) == 1

    # B will use a second, still gated Runtime: A is held until the first gate opens.
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    second_runtime = custom_runtime(client, GatedPlugin)
    second_plugin = second_runtime.test_plugin
    second_calls = counting(second_runtime)

    open_gate(client, first_plugin.gate)
    assert wait_terminal(client, a)["status"] == "succeeded"
    wait_status(client, b, "running")
    until(lambda: second_plugin.started.is_set(), message="B started")
    assert status_of(client, c) == "cancelled"
    a_done = run_row(engine_of(client), a)["finished_at"]
    b_claimed = run_row(engine_of(client), b)["created_at"]
    assert a_done <= b_claimed  # the slot was free only after A's final state was saved

    stopped = cancel(client, b)
    assert stopped["accepted"] is True and stopped["status"] == "running"
    assert stopped["stop_requested"] is True
    running = detail(client, b)
    assert running["status"] == "running" and running["stop_requested"] is True
    assert running["run"]["status"] == "stopping"
    open_gate(client, second_plugin.gate)
    final_b = wait_terminal(client, b)
    assert final_b["status"] == "cancelled"
    assert final_b["run"]["error"] is None
    assert len(all_events(client, b)) >= 1  # the process it produced is kept
    assert second_calls[0] == 1

    review = client.post(
        f"/api/v1/tasks/{a}/review", json={"status": "accepted", "comment": "已核对"}
    )
    assert review.status_code == 200, review.text
    assert detail(client, a)["status"] == "succeeded"
    assert second_calls[0] == 1  # review never creates a new run


def test_concurrency_limit_is_never_exceeded(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    runtime = custom_runtime(client, GatedPlugin)
    plugin = runtime.test_plugin
    calls = counting(runtime)
    ids = [create(client, title=f"task-{index}") for index in range(3)]
    until(lambda: sum(status_of(client, item) == "running" for item in ids) == 2)
    assert sum(status_of(client, item) == "queued" for item in ids) == 1
    assert len(run_rows(engine_of(client))) == 2
    assert calls[0] == 2
    # Both running tasks are real, separate Runtime runs with their own workspaces.
    rows = _runs_for(engine_of(client), ids)
    assert len({row["runtime_run_id"] for row in rows}) == 2
    assert len({row["workspace_ref"] for row in rows}) == 2
    open_gate(client, plugin.gate)
    for task_id in ids[:2]:
        cancel(client, task_id)
    for task_id in ids[:2]:
        wait_terminal(client, task_id)


def test_claim_is_exclusive_and_cannot_win_against_a_cancel(chat_env, monkeypatch) -> None:
    client = chat_env
    idle_worker(client, 0, monkeypatch)
    idle_worker(client, 1, monkeypatch)
    ids = [create(client) for _ in range(4)]
    test_session = sessionmaker(bind=engine_of(client), expire_on_commit=False)
    identity = settings.chat_identity_id

    def claim(task_id: str):
        with test_session() as db, db.begin():
            return claim_task(
                db,
                "thread-worker",
                utc_now(),
                {},
                "tasks/{task_id}",
                "mock",
                None,
                "local",
                task_id=task_id,
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        won = list(pool.map(lambda _: claim(ids[0]), range(8)))
    assert sum(item is not None for item in won) == 1
    assert len(_runs_for(engine_of(client), [ids[0]])) == 1

    def race(task_id: str) -> None:
        barrier = threading.Barrier(2)

        def try_claim() -> None:
            barrier.wait()
            claim(task_id)

        def try_cancel() -> None:
            barrier.wait()
            with test_session() as db, db.begin():
                request_cancel(db, identity, task_id, utc_now())

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda fn: fn(), (try_claim, try_cancel)))

    for task_id in ids[1:]:
        race(task_id)
        row = task_row(engine_of(client), task_id)
        runs = _runs_for(engine_of(client), [task_id])
        if row["status"] == "cancelled":
            assert runs == []  # the cancel won: no run, no CLI
        else:
            assert row["status"] == "running" and len(runs) == 1
            assert row["stop_requested"] is True  # the Worker will stop it


def test_a_stop_registered_before_the_cli_starts_prevents_the_launch(
    chat_env, monkeypatch
) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    runtime = custom_runtime(client)
    calls = counting(runtime)
    hold = threading.Event()
    workers = tasks_service(client)._workers
    for worker in workers:
        original = worker._prepare

        def held(active, _original=original) -> list[tuple[str, str]]:
            hold.wait(timeout=5)
            return _original(active)

        monkeypatch.setattr(worker, "_prepare", held)
    task_id = create(client)
    wait_status(client, task_id, "running")
    result = cancel(client, task_id)
    assert result["accepted"] is True
    hold.set()
    final = wait_terminal(client, task_id)
    assert final["status"] == "cancelled" and final["run"]["started"] is False
    assert calls[0] == 0  # nothing was handed to the Runtime


def test_stop_during_execution_shows_stopping_then_cancelled(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client, SlowStopPlugin)
    task_id = create(client)
    wait_status(client, task_id, "running")
    until(lambda: detail(client, task_id)["run"]["started"] is True)
    first = cancel(client, task_id)
    assert first["accepted"] is True and first["status"] == "running"
    assert first["stop_requested"] is True
    again = cancel(client, task_id)
    assert again["accepted"] is True  # repeating a stop is safe
    mid = detail(client, task_id)
    assert mid["status"] == "running" and mid["stop_requested"] is True
    assert mid["run"]["status"] == "stopping"
    final = wait_terminal(client, task_id)
    assert final["status"] == "cancelled"
    assert final["run"]["status"] == "cancelled"
    assert run_row(engine_of(client), task_id)["cleanup_confirmed"] is True
    after = cancel(client, task_id)
    assert after["accepted"] is False and after["status"] == "cancelled"


def test_runtime_timeout_is_failed_timed_out(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client, timeout_seconds=1.0)
    set_task_cfg(client, timeout_seconds=1.0)
    task_id = create(client)
    final = wait_terminal(client, task_id)
    assert final["status"] == "failed"
    assert final["run"]["error"]["code"] == "timed_out"
    assert "超时" in final["run"]["error"]["message"]


def test_stop_requested_by_the_watchdog_is_not_a_user_cancel(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client, timeout_seconds=120.0)
    set_task_cfg(client, timeout_seconds=120.0)
    clock = use_fake_clock(client)
    task_id = create(client)
    wait_status(client, task_id, "running")
    until(lambda: detail(client, task_id)["run"]["started"] is True)
    clock.advance(121)
    on_loop(client, tasks_service(client)._inspect())
    assert task_row(engine_of(client), task_id)["timeout_requested"] is True
    # A user stop arriving afterwards must not rewrite the first reason.
    answer = cancel(client, task_id)
    assert answer["accepted"] is True
    final = wait_terminal(client, task_id)
    assert final["status"] == "failed"
    assert final["run"]["error"]["code"] == "timed_out"


def test_a_user_stop_keeps_its_reason_when_the_watchdog_passes_the_limit(
    chat_env, monkeypatch
) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client)
    clock = use_fake_clock(client)
    task_id = create(client)
    wait_status(client, task_id, "running")
    until(lambda: detail(client, task_id)["run"]["started"] is True)
    assert cancel(client, task_id)["accepted"] is True
    clock.advance(121)
    on_loop(client, tasks_service(client)._inspect())
    final = wait_terminal(client, task_id)
    assert final["status"] == "cancelled"
    assert final["run"]["error"] is None


def test_watchdog_reminds_once_resets_on_real_events_and_times_out(
    chat_env, monkeypatch
) -> None:
    """The lesson's controllable timeline: t=150 warn, t=180 no repeat, t=200
    reset, t=600 stop and save `failed/timed_out`."""
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    runtime = custom_runtime(client, GatedPlugin, timeout_seconds=600.0)
    plugin = runtime.test_plugin
    set_task_cfg(client, timeout_seconds=600.0)
    clock = use_fake_clock(client)
    task_id = create(client)
    wait_status(client, task_id, "running")
    until(lambda: detail(client, task_id)["run"]["started"] is True)
    initial_activity = run_row(engine_of(client), task_id)["last_activity_at"]

    clock.advance(150)
    on_loop(client, tasks_service(client)._inspect())
    def warnings():
        return [item for item in all_events(client, task_id) if item["category"] == "no_recent_output"]

    assert len(warnings()) == 1
    assert status_of(client, task_id) == "running"
    assert run_row(engine_of(client), task_id)["last_activity_at"] == initial_activity

    clock.advance(30)
    on_loop(client, tasks_service(client)._inspect())
    assert len(warnings()) == 1  # no repeat in the same silent stretch

    open_gate(client, plugin.gate)





    import os as _os

    until(lambda: any(item["type"] == "output" for item in all_events(client, task_id)))
    assert run_row(engine_of(client), task_id)["last_activity_at"] > initial_activity

    clock.advance(121)
    on_loop(client, tasks_service(client)._inspect())
    assert len(warnings()) == 2  # a new event allows a new reminder
    assert status_of(client, task_id) == "running"  # a reminder never stops a task

    clock.advance(299)  # t=600: reaching the limit must stop the run
    on_loop(client, tasks_service(client)._inspect())
    final = wait_terminal(client, task_id)
    assert final["status"] == "failed"
    assert final["run"]["error"]["code"] == "timed_out"
    saved = all_events(client, task_id)
    assert [item["sequence"] for item in saved] == list(range(1, len(saved) + 1))
    assert sum(item["type"] == "finished" for item in saved) == 1


def test_unconfirmed_cleanup_is_interrupted_and_cannot_be_reviewed(
    chat_env, monkeypatch
) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client, UnconfirmedPlugin)
    task_id = create(client)
    wait_status(client, task_id, "running")
    until(lambda: detail(client, task_id)["run"]["started"] is True)
    assert cancel(client, task_id)["accepted"] is True
    final = wait_terminal(client, task_id)
    assert final["status"] == "interrupted"
    assert final["run"]["error"]["code"] == "cleanup_unconfirmed"
    assert run_row(engine_of(client), task_id)["cleanup_confirmed"] is False
    assert run_row(engine_of(client), task_id)["resource_ref"]
    response = client.post(f"/api/v1/tasks/{task_id}/review", json={"status": "accepted"})
    assert response.status_code == 409


def test_output_limit_keeps_reading_to_the_final_result(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", "large")
    custom_runtime(client)
    set_task_cfg(client, max_events_bytes=2048)
    task_id = create(client)
    final = wait_terminal(client, task_id)
    assert final["status"] == "succeeded"
    assert final["run"]["truncated"] is True
    assert "Mock 分析结果" in final["run"]["result"]
    saved = all_events(client, task_id)
    assert sum(item["type"] == "output" for item in saved) <= 3
    assert sum(item["truncated"] for item in saved) == 1
    assert any(item["category"] == "output_save_limit" for item in saved)
    assert saved[-1]["type"] == "finished"
    assert [item["sequence"] for item in saved] == list(range(1, len(saved) + 1))


def test_unreported_usage_stays_null(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", "nonzero")
    custom_runtime(client)
    task_id = create(client)
    final = wait_terminal(client, task_id)
    assert final["status"] == "failed"
    usage = final["run"]["usage"]
    assert usage is not None
    for field in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
        assert usage[field] is None
    assert usage["source"] is None and usage["cost"] is None


def test_final_save_failure_pauses_claiming_then_recovers(chat_env, monkeypatch) -> None:
    client = chat_env
    idle_worker(client, 1, monkeypatch)
    monkeypatch.setattr(settings, "runtime_mock_scenario", "success")
    runtime = custom_runtime(client)
    calls = counting(runtime)
    write_real = worker_module.finish_run
    down = [True]

    def failing(db, finish, now):
        if down[0]:
            raise RuntimeError("simulated database failure")
        return write_real(db, finish, now)

    monkeypatch.setattr(worker_module, "finish_run", failing)
    # Keep the settler from recovering during the simulated outage.
    tasks_service(client)._watchdog_interval_seconds = 5.0
    a = create(client, title="A")
    b = create(client, title="B")
    until(lambda: tasks_service(client).paused is True, message="claiming paused")
    assert calls[0] == 1
    assert status_of(client, b) == "queued"
    time.sleep(0.3)
    assert calls[0] == 1 and status_of(client, b) == "queued"

    down[0] = False
    tasks_service(client)._watchdog_interval_seconds = 0.05
    assert wait_terminal(client, a)["status"] == "interrupted"
    assert detail(client, a)["run"]["error"]["code"] == "final_state_unconfirmed"
    assert wait_terminal(client, b)["status"] == "succeeded"
    assert calls[0] == 2  # no CLI was re-run; the second task was claimed after recovery
    assert tasks_service(client).paused is False


def test_restart_marks_in_flight_interrupted_and_keeps_queued(chat_env, monkeypatch) -> None:
    client = chat_env
    tasks_service(client).gate.paused = True
    monkeypatch.setattr(settings, "runtime_mock_scenario", "success")
    runtime = custom_runtime(client)
    calls = counting(runtime)
    queued, claimed, running = (create(client, title=name) for name in ("Q", "C", "R"))
    test_session = sessionmaker(bind=engine_of(client), expire_on_commit=False)
    with test_session() as db, db.begin():
        claim_task(
            db, "old-process", utc_now(), {}, "tasks/{task_id}", "mock", None, "local",
            task_id=claimed,
        )
        claim_task(
            db, "old-process", utc_now(), {}, "tasks/{task_id}", "mock", None, "local",
            task_id=running,
        )

    counts = on_loop(client, asyncio.to_thread(tasks_service(client)._recover))
    assert counts == {"tasks": 2, "runs": 2}
    assert status_of(client, queued) == "queued"
    for task_id in (claimed, running):
        final = detail(client, task_id)
        assert final["status"] == "interrupted"
        assert final["run"]["error"]["code"] == "service_interrupted"
    assert calls[0] == 0

    # The queued task still runs; the interrupted ones are never re-run.
    tasks_service(client).gate.paused = False
    tasks_service(client).wake()
    assert wait_terminal(client, queued)["status"] == "succeeded"
    assert calls[0] == 1


def test_orphaned_run_is_settled_without_another_cli(chat_env, monkeypatch) -> None:
    client = chat_env
    idle_worker(client, 0, monkeypatch)
    idle_worker(client, 1, monkeypatch)
    monkeypatch.setattr(settings, "runtime_mock_scenario", "success")
    runtime = custom_runtime(client)
    calls = counting(runtime)
    task_id = create(client)
    test_session = sessionmaker(bind=engine_of(client), expire_on_commit=False)
    with test_session() as db, db.begin():
        claim_task(
            db, "gone-worker", utc_now(), {}, "tasks/{task_id}", "mock", None, "local",
            task_id=task_id,
        )
    set_task_cfg(client, stop_grace_seconds=0.4)
    clock = use_fake_clock(client)
    clock.advance(1.0)
    on_loop(client, tasks_service(client)._inspect())
    final = wait_terminal(client, task_id)
    assert final["status"] == "interrupted"
    assert final["run"]["error"]["code"] == "handle_lost"
    assert calls[0] == 0
