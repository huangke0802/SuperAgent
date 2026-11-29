from __future__ import annotations

from sqlalchemy import select, text

from app.db.models import ChatRun, ChatUsage
from tests.chat_helpers import CHAT_PREFIX, new_session, read_all, send, session_row


def test_migration_creates_chat_tables_on_empty_database(chat_database) -> None:
    with chat_database.connect() as connection:
        tables = set(
            connection.execute(text("SHOW TABLES")).scalars()
        )
    assert {
        "alembic_version",
        "system_metadata",
        "chat_sessions",
        "chat_runs",
        "chat_messages",
        "chat_usage",
        "tasks",
        "task_runs",
        "task_events",
        "task_usage",
        "task_artifacts",
        "automations",
        "automations_runs",
    } <= tables
    with chat_database.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        column = connection.execute(
            text(
                "SELECT IS_NULLABLE, DATETIME_PRECISION FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'chat_runs' "
                "AND COLUMN_NAME = 'submitted_at'"
            )
        ).one()
    assert version == "0005"
    # The write-ahead marker: absent for every run that was never handed over.
    assert tuple(column) == ("YES", 6)


def test_task_tables_match_their_models(chat_database) -> None:
    """The migration and the models describe the same tables, indexes and keys."""
    from sqlalchemy import UniqueConstraint, inspect

    from app.db import models

    inspector = inspect(chat_database)
    connection = chat_database.connect()
    for model in (
        models.Task,
        models.TaskRun,
        models.TaskEvent,
        models.TaskUsage,
        models.TaskArtifact,
        models.Automation,
        models.AutomationRun,
    ):
        table = model.__table__
        migrated = {column["name"]: column for column in inspector.get_columns(table.name)}
        assert list(migrated) == [column.name for column in table.columns]
        for column in table.columns:
            assert migrated[column.name]["nullable"] == column.nullable, column.name
            if column.name.endswith("_at") or column.name in ("created_at", "updated_at"):
                precision = connection.execute(
                    text(
                        "SELECT DATETIME_PRECISION FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table "
                        "AND COLUMN_NAME = :column"
                    ),
                    {"table": table.name, "column": column.name},
                ).scalar_one()
                assert precision == 6, (table.name, column.name)
        indexes = {index["name"]: index for index in inspector.get_indexes(table.name)}
        for index in table.indexes:
            assert indexes[index.name]["column_names"] == [c.name for c in index.columns]
        uniques = {item["name"] for item in inspector.get_unique_constraints(table.name)}
        expected = {
            constraint.name
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        if table.name == "task_events":
            # MySQL reports the composite uniqueness as the primary key.
            expected.discard("uq_task_events_run_sequence")
        assert expected <= uniques
        # A task runs at most once; event sequences are allocated once.
        if table.name == "task_runs":
            assert "uq_task_runs_task" in uniques
        if table.name == "task_events":
            assert inspector.get_pk_constraint(table.name)["constrained_columns"] == [
                "task_run_id",
                "sequence",
            ]
        keys = {
            (key["name"], tuple(key["constrained_columns"]), key["referred_table"])
            for key in inspector.get_foreign_keys(table.name)
        }
        assert keys == {
            (fk.name, (fk.parent.name,), fk.column.table.name)
            for fk in table.foreign_keys
        }
    connection.close()


def test_session_create_list_and_messages(chat_env) -> None:
    client = chat_env
    response = client.post(f"{CHAT_PREFIX}/sessions", json={})
    assert response.status_code == 201
    body = response.json()
    assert body["code"] == "OK"
    assert response.headers["X-Request-ID"] == body["request_id"]
    session = body["data"]
    assert set(session) == {"session_id", "title", "status", "created_at"}
    assert session["status"] == "idle"
    assert session["title"] == "新对话"

    listed = client.get(f"{CHAT_PREFIX}/sessions").json()["data"]["sessions"]
    assert [item["session_id"] for item in listed] == [session["session_id"]]
    assert set(listed[0]) == {"session_id", "title", "status", "updated_at", "error"}
    assert listed[0]["error"] is None

    history = client.get(f"{CHAT_PREFIX}/sessions/{session['session_id']}/messages")
    assert history.status_code == 200
    assert history.json()["data"] == {
        "session_id": session["session_id"],
        "status": "idle",
        "error": None,
        "messages": [],
    }


def test_unknown_session_is_safe_404(chat_env) -> None:
    client = chat_env
    for method, path in [
        ("get", f"{CHAT_PREFIX}/sessions/nope/messages"),
        ("post", f"{CHAT_PREFIX}/sessions/nope/stop"),
    ]:
        if method == "post":
            response = client.post(path, json={})
        else:
            response = client.get(path)
        assert response.status_code == 404
        assert response.json()["code"] == "NOT_FOUND"
    with send(client, "nope") as response:
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("application/json")


def test_blank_and_oversized_messages_are_422_and_start_nothing(chat_env) -> None:
    client = chat_env
    session_id = new_session(client)
    for content in ["", "   \n\t"]:
        response = client.post(
            f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": content}
        )
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "VALIDATION_ERROR"
    response = client.post(
        f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={"content": "字" * 20000}
    )
    assert response.status_code == 422
    response = client.post(f"{CHAT_PREFIX}/sessions/{session_id}/messages", json={})
    assert response.status_code == 422

    data = client.get(f"{CHAT_PREFIX}/sessions/{session_id}/messages").json()["data"]
    assert data["messages"] == []
    assert data["status"] == "idle"


def test_history_is_stable_and_matches_streamed_reply(chat_env, chat_database) -> None:
    client = chat_env
    session_id = new_session(client)
    events_per_turn = []
    for content in ("第一问", "第二问"):
        with send(client, session_id, content) as response:
            events_per_turn.append(read_all(response))
    first_events, second_events = events_per_turn

    for events in (first_events, second_events):
        types = [name for name, _ in events]
        assert types[0] == "accepted"
        assert types[-1] == "finished"
        assert types.count("finished") == 1
        assert [payload["sequence"] for _, payload in events] == list(range(1, len(events) + 1))
        assert all(payload["session_id"] == session_id for _, payload in events)
        assert events[-1][1]["data"]["saved"] is True
        assert events[-1][1]["data"]["status"] == "succeeded"
    first_run = first_events[0][1]["run_id"]
    assert first_run != second_events[0][1]["run_id"]

    data = client.get(f"{CHAT_PREFIX}/sessions/{session_id}/messages").json()["data"]
    roles = [message["role"] for message in data["messages"]]
    assert roles == ["user", "assistant", "user", "assistant"]
    assert data["messages"][0]["content"] == "第一问"
    # The complete result replaces the streamed pieces; nothing is appended twice.
    assert data["messages"][1]["content"].startswith("Mock 分析结果（测试数据）：mock-session-")
    assert "正在读取会员提醒规则" not in data["messages"][1]["content"]
    assert data["messages"][1]["run_id"] == first_run
    assert data["messages"][1]["status"] == "succeeded"
    assert data["messages"][0]["status"] is None
    assert data["messages"][0]["usage"] is None
    assert data["messages"][1]["usage"]["source"] == "mock-test"
    assert data["messages"][0]["created_at"].endswith("Z")
    assert data["messages"][0]["created_at"] < data["messages"][1]["created_at"]

    listed = client.get(f"{CHAT_PREFIX}/sessions").json()["data"]["sessions"]
    assert listed[0]["title"] == "第一问"
    assert listed[0]["status"] == "idle"

    with chat_database.connect() as connection:
        runs = connection.execute(
            select(ChatRun).where(ChatRun.session_id == session_id).order_by(ChatRun.created_at)
        ).mappings().all()
        usage = connection.execute(select(ChatUsage)).mappings().all()
        assert [run["status"] for run in runs] == ["succeeded", "succeeded"]
        assert all(run["runtime_run_id"] for run in runs)
        assert "runtime_run_id" not in data["messages"][1]
        assert len(usage) == 2
        assert usage[0]["input_tokens"] == 42 and usage[0]["output_tokens"] == 8
        assert usage[0]["cache_read_tokens"] is None
        assert usage[0]["cost"] is None and usage[0]["currency"] is None


def test_two_turns_resume_the_same_cli_session(chat_env, chat_database) -> None:
    client = chat_env
    session_id = new_session(client)
    refs = []
    for _ in range(2):
        with send(client, session_id) as response:
            read_all(response)
        data = client.get(f"{CHAT_PREFIX}/sessions/{session_id}/messages").json()["data"]
        # The mock echoes the CLI session reference it was resumed with.
        refs.append(data["messages"][-1]["content"].split("：", 1)[1])
    assert refs[0] == refs[1]
    row = session_row(chat_database, session_id)
    assert row.cli_launch_state == "started"
    assert row.cli_session_id == refs[0]
    assert row.cli_type == "mock"
    assert row.cli_env_key.startswith("mock:local:")
    assert row.current_run_id is None and row.status == "idle"
    assert row.workspace_ref == f"chat/{session_id}"
    assert (client.app.state.chat.cfg.workspace_root / "chat" / session_id).is_dir()
