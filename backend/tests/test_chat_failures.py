"""Chat behaviour under failure, cancellation, limits and restart."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chat.maintenance import main as maintenance_main
from app.chat.maintenance import resource_state
from app.chat.service import _failed
from app.chat.storage import attach_runtime, mark_running, save_final
from app.core.config import settings
from app.db.ids import new_id
from app.db.models import ChatMessage, ChatRun, ChatSession, utc_now
from tests.chat_helpers import (
    CHAT_PREFIX,
    counting,
    custom_runtime,
    engine_of,
    new_session,
    parse_sse,
    read_all,
    rest,
    run_row,
    send,
    service,
    set_limits,
    session_row,
    until,
    wait_finished,
)
from tests.runtime_fakes import FailingPlugin, GatedPlugin, UnconfirmedPlugin

WAITING = "cancel"  # mock scenario: emits one line, then waits to be stopped


def stop(client, session_id: str) -> dict:
    response = client.post(f"{CHAT_PREFIX}/sessions/{session_id}/stop", json={})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def history(client, session_id: str) -> dict:
    return client.get(f"{CHAT_PREFIX}/sessions/{session_id}/messages").json()["data"]


def test_stop_ends_the_run_and_keeps_partial_text(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client)
    session_id = new_session(client)
    with send(client, session_id) as response:
        lines = response.iter_lines()
        accepted = until(lines, "accepted")
        until(lines, "started")
        # The user has seen the first line before pressing stop.
        assert until(lines, "output")["data"]["text"] == "测试运行已进入等待阶段"
        first = stop(client, session_id)
        assert first == {
            "session_id": session_id,
            "run_id": accepted["run_id"],
            "accepted": True,
            "status": "stopping",
        }
        # A repeated stop is accepted and changes nothing.
        assert stop(client, session_id) == first
        events = rest(lines)

    finished = events[-1]
    assert finished[0] == "finished"
    assert finished[1]["data"] == {"status": "cancelled", "saved": True, "truncated": False}
    assert not any(name == "error" for name, _ in events)

    data = history(client, session_id)
    assert data["status"] == "idle"
    reply = data["messages"][-1]
    assert reply["status"] == "cancelled"
    assert reply["content"] == "测试运行已进入等待阶段"
    assert reply["error"] is None
    assert run_row(engine_of(client), accepted["run_id"])["status"] == "cancelled"


def test_stop_with_nothing_running_is_not_accepted(chat_env) -> None:
    client = chat_env
    session_id = new_session(client)
    assert stop(client, session_id) == {
        "session_id": session_id,
        "run_id": None,
        "accepted": False,
        "status": "idle",
    }


def test_second_send_while_running_is_409_and_starts_nothing(chat_env) -> None:
    client = chat_env
    runtime = custom_runtime(client, GatedPlugin)
    plugin = runtime.test_plugin
    calls = counting(runtime)
    session_id = new_session(client)
    other_id = new_session(client)
    with send(client, session_id) as response:
        lines = response.iter_lines()
        accepted = until(lines, "accepted")
        until(lines, "started")

        second = client.post(
            f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "插队"}
        )
        assert second.status_code == 409, second.text
        assert second.json()["code"] == "SESSION_RUNNING"
        assert second.headers["content-type"].startswith("application/json")

        # Another session is independent and may run at the same time.
        with send(client, other_id) as other:
            other_lines = other.iter_lines()
            until(other_lines, "started")
            assert calls[0] == 2  # one per session: nothing was queued or duplicated
            plugin.gate.set()
            until(other_lines, "finished")
        until(lines, "finished")

    with engine_of(client).connect() as connection:
        assert connection.execute(select(ChatRun)).all().__len__() == 2
    assert wait_finished(client, session_id)["status"] == "idle"
    assert history(client, session_id)["messages"][0]["run_id"] == accepted["run_id"]


def test_disconnect_after_accept_keeps_the_run_and_saves_it(chat_env) -> None:
    client = chat_env
    runtime = custom_runtime(client, GatedPlugin)
    plugin = runtime.test_plugin
    calls = counting(runtime)
    session_id = new_session(client)
    with send(client, session_id) as response:
        lines = response.iter_lines()
        until(lines, "accepted")
        until(lines, "started")
    # The page is closed here. Unsubscribing must not cancel or add a reader.
    plugin.gate.set()
    data = wait_finished(client, session_id)
    assert data["status"] == "idle"
    reply = data["messages"][-1]
    assert reply["status"] == "succeeded"
    assert reply["content"].startswith("Mock 分析结果（测试数据）：")
    assert reply["usage"]["input_tokens"] == 42
    assert calls[0] == 1


def test_display_limit_stops_appending_once_and_the_run_still_completes(
    chat_env, monkeypatch
) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", "flood")
    set_limits(client, max_reply_bytes=1024)
    custom_runtime(client)
    session_id = new_session(client)
    with send(client, session_id) as response:
        events = read_all(response)

    outputs = [payload["data"] for name, payload in events if name == "output"]
    notices = [item for item in outputs if item["truncated"]]
    assert len(notices) == 1  # the user is told once
    shown = "".join(item["text"] for item in outputs)
    size = len(shown.encode("utf-8"))
    # Stopped at the limit; at most one 3-byte character of room is left unused.
    assert 1024 - 3 < size <= 1024
    assert shown.encode("utf-8").decode("utf-8") == shown  # cut on a character boundary
    assert not [name for name, _ in events if name == "error"]
    usage = [payload["data"] for name, payload in events if name == "usage"]
    assert usage and usage[0]["input_tokens"] == 42  # usage is not cut with the text

    # The CLI's complete result is short and reliable: it replaces the truncated display.
    assert events[-1][1]["data"] == {"status": "succeeded", "saved": True, "truncated": False}
    reply = wait_finished(client, session_id)["messages"][-1]
    assert reply["truncated"] is False
    assert reply["content"].startswith("Mock 分析结果（测试数据）：")


def test_oversized_complete_result_is_cut_on_a_utf8_boundary(chat_env, monkeypatch) -> None:
    client = chat_env
    set_limits(client, max_reply_bytes=1024)
    svc = service(client)
    from app.chat.service import _Collector
    from app.runtime.contracts import FinalStatus, RunResult

    collector = _Collector(1024)
    run_id = new_id()

    def outcome() -> Any:
        return svc._outcome(
            run_id,
            RunResult(
                run_id="runtime-run",
                status=FinalStatus.SUCCEEDED,
                text="学" * 2000,
                started_at=None,
                ended_at=utc_now(),
                session_ref="ref",
            ),
            collector,
        )

    result = client.portal.call(outcome)
    assert result.truncated is True and result.status == "succeeded"
    raw = result.text.encode("utf-8")
    assert len(raw) == 1023  # 341 whole characters: never inside a 3-byte character
    assert raw.decode("utf-8") == "学" * 341


def test_runtime_display_truncation_is_a_notice_not_an_error(chat_env) -> None:
    """The Runtime's own display-buffer limit is reported as truncation, not failure."""
    client = chat_env
    svc = service(client)
    from app.chat.service import ActiveTurn, _Collector
    from app.runtime.contracts import EventType, RunEvent

    async def feed() -> list:
        turn = ActiveTurn("session-under-test", 16, 65536)
        turn.run_id = "run-under-test"
        collector = _Collector(4096)
        event = RunEvent(
            run_id="runtime-run",
            sequence=1,
            type=EventType.ERROR,
            error_category="display_truncated",
            text="display buffer exceeded; later output discarded",
        )
        for _ in range(3):  # repeated notices must not repeat the event
            await svc._on_event(turn, event, collector)
        turn.channel.finish()
        return [
            (name, payload["data"], collector.truncated)
            async for name, payload in _parsed(turn.channel.stream(0.05))
        ]

    async def _parsed(frames):
        from tests.chat_helpers import parse_sse

        async def lines():
            async for frame in frames:
                for line in frame.split("\n"):
                    yield line

        for item in parse_sse([line async for line in lines()]):
            yield item

    events = client.portal.call(feed)
    assert events == [("output", {"text": "", "truncated": True}, True)]
    assert collector_truncated(events) is True


def collector_truncated(events) -> bool:
    return all(item[2] for item in events)


def test_slow_sse_reader_is_dropped_but_the_run_finishes(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", "flood")
    set_limits(client, sse_queue_events=1)
    custom_runtime(client)
    session_id = new_session(client)
    with send(client, session_id) as response:
        # Do not read at all until the whole run is over: the display is "stuck".
        data = wait_finished(client, session_id)
        events = read_all(response)
    # The stream ended early (a few events were already in flight in the response
    # pipeline), and the CLI reader was never held back by it.
    names = [name for name, _ in events]
    assert names[0] == "accepted" and len(names) < 10
    assert "usage" not in names and "finished" not in names
    assert data["status"] == "idle"
    assert data["messages"][-1]["status"] == "succeeded"
    assert data["messages"][-1]["usage"]["output_tokens"] == 8


def test_start_failure_has_no_started_event_and_allows_a_new_cli_session(chat_env) -> None:
    client = chat_env
    custom_runtime(client, FailingPlugin)
    session_id = new_session(client)
    with send(client, session_id) as response:
        events = read_all(response)
    types = [name for name, _ in events]
    assert "started" not in types
    assert types[-2:] == ["error", "finished"]
    assert events[-1][1]["data"] == {"status": "failed", "saved": True, "truncated": False}
    code = events[-2][1]["data"]["code"]
    assert isinstance(code, str) and "/" not in code and len(code) <= 40

    data = history(client, session_id)
    reply = data["messages"][-1]
    assert reply["status"] == "failed"
    assert reply["error"]["code"] == code
    assert data["status"] == "idle"
    # Raw exception text with a host path never reaches the browser or the row.
    row = run_row(engine_of(client), events[0][1]["run_id"])
    for shown in (json.dumps(events, ensure_ascii=False), row["error_message"]):
        assert "simulated launch failure" not in shown
        assert str(client.app.state.chat.cfg.workspace_root) not in shown
    assert row["resource_ref"] is None  # nothing was launched

    # The CLI never started, so the next send may begin a new CLI session.
    custom_runtime(client)
    with send(client, session_id) as response:
        events = read_all(response)
    assert events[-1][1]["data"]["status"] == "succeeded"
    assert session_row(engine_of(client), session_id)["cli_launch_state"] == "started"


def test_execution_failure_keeps_received_text_and_history(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", "nonzero")
    custom_runtime(client)
    session_id = new_session(client)
    with send(client, session_id) as response:
        events = read_all(response)

    assert events[-1][1]["data"] == {"status": "failed", "saved": True, "truncated": False}
    data = history(client, session_id)
    assert data["status"] == "idle"
    assert [message["role"] for message in data["messages"]] == ["user", "assistant"]
    reply = data["messages"][-1]
    assert reply["status"] == "failed"
    # No reliable complete result: the received pieces are kept, not replaced.
    assert "正在读取会员提醒规则" in reply["content"]
    assert reply["error"]["code"] and reply["error"]["message"]


def test_timeout_is_reported_as_timed_out(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client, timeout_seconds=0.4)
    session_id = new_session(client)
    with send(client, session_id) as response:
        events = read_all(response)
    assert events[-1][1]["data"]["status"] == "timed_out"
    reply = history(client, session_id)["messages"][-1]
    assert reply["status"] == "timed_out"
    assert reply["error"]["code"] == "timeout"
    assert reply["content"] == "测试运行已进入等待阶段"


def test_resume_failure_is_an_explicit_error_not_a_new_cli_session(chat_env) -> None:
    client = chat_env
    session_id = new_session(client)
    with send(client, session_id) as response:
        read_all(response)
    # The CLI's own session state is gone (e.g. its directory was removed).
    workspace = client.app.state.chat.cfg.workspace_root / "chat" / session_id
    for path in workspace.glob("*.json"):
        path.unlink()
    runtime = custom_runtime(client)
    calls = counting(runtime)

    with send(client, session_id, "第二问") as response:
        events = read_all(response)
    assert calls[0] == 1
    assert events[-1][1]["data"]["status"] == "failed"
    errors = [payload["data"] for name, payload in events if name == "error"]
    assert errors[-1]["code"] == "session_not_found"
    assert "恢复" in errors[-1]["message"]
    data = history(client, session_id)
    # The failed turn is recorded and the history is intact.
    assert [message["status"] for message in data["messages"]] == [
        None,
        "succeeded",
        None,
        "failed",
    ]


def test_resume_refused_when_the_reference_or_environment_is_unusable(chat_env) -> None:
    client = chat_env
    session_id = new_session(client)
    with send(client, session_id) as response:
        read_all(response)
    svc = service(client)
    original = svc.cfg

    def set_session(**values) -> None:
        statement = (
            ChatSession.__table__.update().where(ChatSession.id == session_id).values(**values)
        )
        with engine_of(client).begin() as connection:
            connection.execute(statement)

    def refused(code: str) -> None:
        response = client.post(
            f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "继续"}
        )
        assert response.status_code == 409, response.text
        assert response.json()["code"] == code

    try:
        svc.cfg = replace(original, resume_supported=False)
        refused("RESUME_UNSUPPORTED")
        svc.cfg = original
        set_session(cli_env_key="mock:docker:other")
        refused("RESUME_ENVIRONMENT_CHANGED")
        set_session(cli_env_key=original.cli_env_key, cli_session_id=None)
        refused("RESUME_REFERENCE_MISSING")
    finally:
        svc.cfg = original
    # Nothing was sent to the CLI, and nothing was recorded.
    assert len(history(client, session_id)["messages"]) == 2


def test_stop_before_the_handle_exists_is_honoured_once_published(chat_env, monkeypatch) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    runtime = custom_runtime(client)
    gate = asyncio.Event()
    real = runtime.submit
    seen = []

    async def delayed(request):
        seen.append(request)
        await gate.wait()  # the handle does not exist yet
        return await real(request)

    runtime.submit = delayed

    session_id = new_session(client)
    with send(client, session_id) as response:
        lines = response.iter_lines()
        until(lines, "accepted")
        result = stop(client, session_id)  # nothing to cancel yet: remember it
        assert result["accepted"] is True and result["status"] == "stopping"
        gate.set()
        events = rest(lines)
    assert len(seen) == 1
    assert events[-1][1]["data"]["status"] == "cancelled"
    assert history(client, session_id)["messages"][-1]["status"] == "cancelled"


def test_cleanup_unconfirmed_blocks_the_session_until_checked(
    chat_env, monkeypatch, capsys
) -> None:
    client = chat_env
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client, UnconfirmedPlugin)
    session_id = new_session(client)
    with send(client, session_id) as response:
        lines = response.iter_lines()
        accepted = until(lines, "accepted")
        until(lines, "started")
        stop(client, session_id)
        events = rest(lines)

    assert events[-1][1]["data"]["status"] == "failed"
    data = history(client, session_id)
    assert data["status"] == "blocked"
    assert data["error"]["code"] == "cleanup_unconfirmed"
    row = run_row(engine_of(client), accepted["run_id"])
    assert row["resource_ref"].startswith("pid:")  # internal; never sent to the browser
    assert "pid:" not in json.dumps(data)

    response = client.post(
        f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "还能发吗"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "SESSION_BLOCKED"
    listed = client.get(f"{CHAT_PREFIX}/sessions").json()["data"]["sessions"]
    assert listed[0]["status"] == "blocked"
    assert listed[0]["error"]["code"] == "cleanup_unconfirmed"

    # The operator tool verifies the old process is gone, then releases the block.
    assert maintenance_main(["unblock", session_id]) == 0
    assert "UNBLOCKED" in capsys.readouterr().out
    assert history(client, session_id)["status"] == "idle"
    # The chat is unblocked, but its stopped run never returned a CLI session
    # reference: continuing is refused with a clear reason, never a silent new CLI.
    response = client.post(
        f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "解除后重试"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "RESUME_REFERENCE_MISSING"
    assert "新建聊天" in response.json()["message"]

    # The service itself is healthy again: a new chat runs normally.
    monkeypatch.setattr(settings, "runtime_mock_scenario", "success")
    custom_runtime(client)
    with send(client, new_session(client), "新的聊天") as response:
        assert read_all(response)[-1][1]["data"]["status"] == "succeeded"


def test_save_failure_blocks_sends_without_rerunning_the_cli(chat_env, monkeypatch) -> None:
    client = chat_env
    svc = service(client)
    runtime = custom_runtime(client)
    calls = counting(runtime)
    attempts = []
    real_save = svc._save_fn

    def failing(db, outcome):
        attempts.append(outcome.run_id)
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(svc, "_save_fn", failing)
    session_id = new_session(client)
    with send(client, session_id) as response:
        events = read_all(response)
    assert calls[0] == 1 and len(attempts) == 3  # only the write was retried
    assert [name for name, _ in events][-2:] == ["error", "finished"]
    assert events[-1][1]["data"]["saved"] is False

    listed = client.get(f"{CHAT_PREFIX}/sessions").json()["data"]["sessions"]
    assert listed[0]["status"] == "save_failed"
    assert listed[0]["error"]["code"] == "save_failed"
    assert history(client, session_id)["status"] == "save_failed"
    response = client.post(
        f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "再来"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "SESSION_SAVE_FAILED"
    assert calls[0] == 1


def test_save_retry_success_clears_the_block(chat_env, monkeypatch) -> None:
    client = chat_env
    svc = service(client)
    runtime = custom_runtime(client)
    counting(runtime)
    attempts = []
    real_save = svc._save_fn

    def flaky(db, outcome):
        attempts.append(outcome.run_id)
        if len(attempts) == 1:
            raise RuntimeError("database unavailable")
        real_save(db, outcome)

    monkeypatch.setattr(svc, "_save_fn", flaky)
    session_id = new_session(client)
    with send(client, session_id) as response:
        events = read_all(response)
    assert len(attempts) == 2
    assert events[-1][1]["data"] == {"status": "succeeded", "saved": True, "truncated": False}
    assert not any(name == "error" for name, _ in events)
    assert history(client, session_id)["status"] == "idle"


def _interrupted_turn(
    engine,
    session_id: str,
    status: str,
    resource_ref: str | None,
    content: str,
    submitted: bool = True,
):
    """Rows exactly as a crash would leave them.

    `submitted` is the write-ahead marker: True once the run was handed to the
    Runtime, False for a run that never got that far.
    """
    now = utc_now()
    run_id, user_id, assistant_id = new_id(), new_id(), new_id()
    with engine.begin() as connection:
        connection.execute(
            ChatRun.__table__.insert(),
            {
                "id": run_id,
                "session_id": session_id,
                "user_message_id": user_id,
                "assistant_message_id": assistant_id,
                "config_snapshot": {},
                "status": status,
                "truncated": False,
                "resource_ref": resource_ref,
                # Rows written before the marker existed have none.
                "submitted_at": now if submitted else None,
                "created_at": now,
            },
        )
        connection.execute(
            ChatMessage.__table__.insert(),
            {
                "id": user_id,
                "session_id": session_id,
                "run_id": run_id,
                "role": "user",
                "content": "崩溃前的问题",
                "created_at": now,
            },
        )
        connection.execute(
            ChatMessage.__table__.insert(),
            {
                "id": assistant_id,
                "session_id": session_id,
                "run_id": run_id,
                "role": "assistant",
                "content": content,
                "status": "pending" if status == "pending" else "streaming",
                "truncated": False,
                "created_at": now,
            },
        )
        connection.execute(
            ChatSession.__table__.update().where(ChatSession.id == session_id),
            {"status": "running", "current_run_id": run_id, "cli_launch_state": "started"},
        )
    return run_id


def test_restart_marks_interrupted_runs_failed_and_never_reruns(chat_env, capsys) -> None:
    client = chat_env
    runtime = custom_runtime(client)
    calls = counting(runtime)
    engine = engine_of(client)
    never_started = new_session(client)
    handed_over = new_session(client)
    gone = new_session(client)
    alive = new_session(client)
    _interrupted_turn(engine, never_started, "pending", None, "", submitted=False)
    # Handed to the Runtime, but the service died before the handle's ids were
    # saved: still `pending`, with no resource recorded.
    _interrupted_turn(engine, handed_over, "pending", None, "", submitted=True)
    dead_pid = _interrupted_turn(engine, gone, "running", "pid:2147483646", "已收到的片段")
    live_pid = _interrupted_turn(engine, alive, "running", f"pid:{os.getpid()}", "仍在运行")

    result = client.portal.call(service(client).start)

    assert result == {"failed": 4, "blocked": 3}
    assert calls[0] == 0  # nothing is re-run
    for session_id, run_id in (
        (gone, dead_pid),
        (alive, live_pid),
        (never_started, None),
        (handed_over, None),
    ):
        reply = history(client, session_id)["messages"][-1]
        assert reply["status"] == "failed"
        assert reply["error"]["code"] == "service_interrupted"

    assert history(client, never_started)["messages"][-1]["content"] == ""
    assert history(client, gone)["messages"][-1]["content"] == "已收到的片段"
    # Never handed over: no process can be alive, so the chat is usable again.
    assert history(client, never_started)["status"] == "idle"
    for session_id in (gone, alive, handed_over):
        assert history(client, session_id)["status"] == "blocked"
        assert history(client, session_id)["error"]["code"] == "service_interrupted_unconfirmed"
        response = client.post(
            f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "继续"}
        )
        assert response.status_code == 409

    # A live process keeps the block, and the refusal is a failing exit code.
    assert maintenance_main(["check", alive]) == 0
    assert "-> running" in capsys.readouterr().out
    assert maintenance_main(["unblock", alive]) == 1
    assert "REFUSED" in capsys.readouterr().out
    # A dead one releases it after the check.
    assert maintenance_main(["unblock", gone]) == 0
    assert "UNBLOCKED" in capsys.readouterr().out
    # No resource recorded: there is nothing to check, so nothing is confirmed.
    # The chat stays blocked; a script cannot mistake this for a success.
    assert maintenance_main(["check", handed_over]) == 0
    assert "-> unknown" in capsys.readouterr().out
    assert maintenance_main(["unblock", handed_over]) == 1
    assert "REFUSED" in capsys.readouterr().out
    assert history(client, alive)["status"] == "blocked"
    assert history(client, handed_over)["status"] == "blocked"
    assert history(client, gone)["status"] == "idle"
    assert calls[0] == 0


def test_nothing_recorded_is_never_reported_as_gone() -> None:
    # Absence of a reference is absence of evidence, not evidence of absence.
    for ref in (None, "", "local", "somewhere-else:1", "pid:not-a-number"):
        state, detail = resource_state(ref)
        assert state == "unknown", (ref, state)
        assert detail
    # Evidence that exists is reported for what it is.
    assert resource_state(f"pid:{os.getpid()}")[0] == "running"
    assert resource_state("pid:2147483646")[0] == "gone"


def test_runtime_id_is_associated_while_the_turn_is_in_flight(chat_env, monkeypatch) -> None:
    client = chat_env
    svc = service(client)
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    runtime = custom_runtime(client, GatedPlugin)
    session_id = new_session(client)
    with send(client, session_id) as response:
        lines = response.iter_lines()
        accepted = until(lines, "started")
        # The turn has not ended and nothing has been saved yet.
        row = run_row(engine_of(client), accepted["run_id"])
        assert row["status"] == "running"
        assert row["submitted_at"] is not None
        assert row["runtime_run_id"] and row["runtime_run_id"] != accepted["run_id"]
        assert row["resource_ref"].startswith("pid:")
        assert row["ended_at"] is None
        stop(client, session_id)
        assert rest(lines)[-1][1]["data"]["status"] == "cancelled"
    assert runtime.test_plugin.gate.is_set()

    # Storage level: associating keeps the run pending until the CLI started,
    # and a failure without ids never erases what an operator needs to check.
    engine = engine_of(client)
    run_id = accepted["run_id"]
    with Session(engine) as db, db.begin():
        db.get(ChatRun, run_id).status = "pending"
        attach_runtime(db, run_id, "runtime-run-1", None)
        db.flush()
        pending = db.get(ChatRun, run_id)
        assert (pending.status, pending.runtime_run_id) == ("pending", "runtime-run-1")
        mark_running(db, run_id, utc_now(), "pid:4242")
        save_final(db, _failed(run_id, "internal_error"))
        db.flush()
        failed = db.get(ChatRun, run_id)
        assert failed.status == "failed"
        assert (failed.runtime_run_id, failed.resource_ref) == ("runtime-run-1", "pid:4242")


def test_run_is_handed_over_only_after_that_is_recorded(chat_env, monkeypatch) -> None:
    client = chat_env
    svc = service(client)
    runtime = custom_runtime(client)
    calls = counting(runtime)
    attempts = []
    real_mark = svc._mark_submitted

    def failing(run_id, submitted_at):
        attempts.append(run_id)
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(svc, "_mark_submitted", failing)
    session_id = new_session(client)
    with send(client, session_id) as response:
        events = read_all(response)

    # Retried like any database write, then the turn fails without a CLI run.
    assert len(attempts) == svc.cfg.save_max_attempts
    assert calls[0] == 0
    errors = [event for event in events if event[0] == "error"]
    assert errors[-1][1]["data"]["code"] == "save_failed"
    assert events[-1][1]["data"] == {"status": "failed", "saved": True, "truncated": False}
    row = run_row(engine_of(client), events[-1][1]["run_id"])
    assert (row["status"], row["submitted_at"], row["runtime_run_id"]) == ("failed", None, None)
    assert history(client, session_id)["status"] == "idle"

    # A flaky first write is retried and the turn then runs normally.
    attempts.clear()

    def flaky(run_id, submitted_at):
        attempts.append(run_id)
        if len(attempts) == 1:
            raise RuntimeError("database unavailable")
        real_mark(run_id, submitted_at)

    monkeypatch.setattr(svc, "_mark_submitted", flaky)
    with send(client, session_id, "数据库恢复后") as response:
        assert read_all(response)[-1][1]["data"]["status"] == "succeeded"
    assert len(attempts) == 2 and calls[0] == 1


def test_unsaved_running_state_still_blocks_the_chat_after_a_restart(
    chat_env, monkeypatch
) -> None:
    client = chat_env
    svc = service(client)
    monkeypatch.setattr(settings, "runtime_mock_scenario", WAITING)
    custom_runtime(client)
    writes = []

    def running_not_saved(run_id, started_at, resource_ref):
        writes.append(run_id)
        raise RuntimeError("database unavailable")

    def final_not_saved(db, outcome):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(svc, "_mark_running", running_not_saved)
    monkeypatch.setattr(svc, "_save_fn", final_not_saved)
    session_id = new_session(client)
    with send(client, session_id) as response:
        lines = response.iter_lines()
        accepted = until(lines, "started")
        stop(client, session_id)
        events = rest(lines)
    assert len(writes) == 1  # the CLI did start
    assert events[-1][1]["data"]["saved"] is False

    # Nothing after the write-ahead marker reached the database.
    row = run_row(engine_of(client), accepted["run_id"])
    assert (row["status"], row["submitted_at"] is not None) == ("pending", True)

    # A restart loses the in-memory failure marker; only the database is left.
    svc._save_failed.clear()
    assert client.portal.call(svc.start) == {"failed": 1, "blocked": 1}
    data = history(client, session_id)
    assert data["status"] == "blocked"
    assert data["error"]["code"] == "service_interrupted_unconfirmed"
    response = client.post(
        f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "继续"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "SESSION_BLOCKED"
