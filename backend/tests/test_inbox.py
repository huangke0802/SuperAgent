from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import inbox as inbox_routes
from app.core.config import settings
from app.db import base, models, session as db_session
from app.db.ids import new_id
from app.db.models import (
    InboxAction,
    InboxAdvancement,
    InboxBackgroundRun,
    InboxBatch,
    InboxBatchEvent,
    InboxEvent,
    InboxProposal,
    InboxSource,
    InboxTracking,
    InboxWorkItem,
    Task,
    TaskDraftRecord,
)
from app.inbox import storage as store
from app.inbox.config import inbox_config_from
from app.inbox.service import InboxService
from app.main import create_app
from app.runtime.config import runtime_config_from_settings
from app.runtime.contracts import FinalStatus, RunResult, RunState
from app.tasks.config import task_config_from
from app.tasks.service import TaskService

IDENTITY = "local-dev"
OWNER = "local-dev"


class FakeHandle:
    def __init__(self, run_id: str, response: dict) -> None:
        self.run_id = run_id
        self._response = response
        self.state = RunState.SUCCEEDED if response.get("ok", True) else RunState.FAILED
        self.released = False

    async def events(self):  # noqa: ANN202
        if False:
            yield None

    async def wait(self) -> RunResult:
        status = FinalStatus.SUCCEEDED if self._response.get("ok", True) else FinalStatus.FAILED
        return RunResult(
            run_id=self.run_id,
            status=status,
            text=self._response.get("text"),
            started_at=datetime.now(timezone.utc),
            ended_at=datetime.now(timezone.utc),
            error_category=self._response.get("error_category"),
            cleanup_confirmed=True,
            usage=None,
        )

    def release(self) -> None:
        self.released = True


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[object] = []
        self.responses: list[dict] = []

    async def submit(self, request):  # noqa: ANN001
        self.calls.append(request)
        response = self.responses.pop(0) if self.responses else {"ok": True, "text": "{}"}
        return FakeHandle(f"runtime-{len(self.calls)}", response)


@pytest.fixture
def env(monkeypatch, tmp_path) -> SimpleNamespace:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    base.Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(settings, "inbox_mock_enabled", True)
    monkeypatch.setattr(settings, "inbox_auto_create_enabled", False)
    monkeypatch.setattr(settings, "inbox_advancement_enabled", False)
    monkeypatch.setattr(settings, "runtime_workspace_root", str(tmp_path / "ws"))
    config = runtime_config_from_settings(settings)
    inbox_cfg = inbox_config_from(settings, config)
    tasks = TaskService(task_config_from(settings, config), None, watchdog_enabled=False)
    runtime = FakeRuntime()
    clock = [datetime(2026, 12, 9, 9, 0, 0)]
    service = InboxService(inbox_cfg, runtime, tasks, clock=lambda: clock[0])
    # Background jobs are driven explicitly in these tests.
    service._spawn = lambda coroutine, name: coroutine.close()  # type: ignore[method-assign]
    yield SimpleNamespace(
        engine=engine,
        db=session_factory,
        service=service,
        runtime=runtime,
        tasks=tasks,
        clock=clock,
        config=inbox_cfg,
    )
    engine.dispose()


def client_for(env) -> TestClient:
    app = create_app(chat_enabled=True)
    app.state.inbox = env.service
    app.state.tasks = env.tasks
    return TestClient(app)


def inject(env, fixture_id: str, external_id: str, *, owner: str = OWNER, text: str | None = None):
    return env.service.inject_mock_event(
        IDENTITY, owner, {"fixture_id": fixture_id, "external_event_id": external_id, "text": text}
    )


def source_id(env, owner: str = OWNER) -> str:
    with env.db() as db:
        return db.scalar(
            select(InboxSource.id).where(
                InboxSource.identity_id == IDENTITY, InboxSource.owner_user_id == owner
            )
        )


def batch_members(env, batch_id: str) -> list[str]:
    with env.db() as db:
        return [
            row.event_id
            for row in db.scalars(
                select(InboxBatchEvent)
                .where(InboxBatchEvent.batch_id == batch_id)
                .order_by(InboxBatchEvent.ordinal)
            ).all()
        ]


def run_batch(env, batch_id: str, response: dict) -> None:
    env.runtime.responses.append(response)
    asyncio.run(env.service._run_batch(IDENTITY, OWNER, batch_id))


def result_json(batch_id: str, refs: list[str], proposals: list[dict]) -> dict:
    return {"ok": True, "text": json.dumps({"batch_id": batch_id, "summary": "三条消息说明同一异常", "proposals": proposals}, ensure_ascii=False)}


def proposal(key: str, disposition: str, ref: str, payload: dict | None = None) -> dict:
    item = {
        "proposal_key": key,
        "disposition": disposition,
        "source_event_ids": [ref],
        "explanation": "根据同线程受控资料判断",
    }
    item.update(payload or {})
    return item


def make_task(env, *, status: str = "queued", title: str = "修复会员提醒") -> Task:
    now = models.utc_now()
    row = Task(
        id=new_id(),
        identity_id=IDENTITY,
        title=title,
        goal="修复受控测试场景的提醒异常",
        acceptance_criteria=["复现、修复并通过指定测试"],
        status=status,
        version=1,
        created_at=now,
        updated_at=now,
    )
    with env.db() as db, db.begin():
        db.add(row)
        db.flush()
    return row


def waiting_task(env, *, confirmed: bool = True, version: int = 1) -> Task:
    now = models.utc_now()
    row = Task(
        id=new_id(),
        identity_id=IDENTITY,
        title="按已确认清单检查",
        goal="使用登记的 Mock 澄清问题验证代答链路",
        acceptance_criteria=["C1"],
        status="waiting_confirmation",
        version=version,
        confirmation_request_id="req-c1",
        confirmation_type="clarification",
        confirmation_question="这次按哪份已确认清单检查？",
        confirmation_snapshot={"question_fixture_id": "C1", "confirmed": confirmed},
        confirmation_expected_version=version,
        confirmation_allowed_actions=["answer", "escalate"],
        confirmation_created_at=now,
        created_at=now,
        updated_at=now,
    )
    with env.db() as db, db.begin():
        db.add(row)
        db.flush()
        store.ensure_tracking(
            db,
            cfg=env.config,
            identity_id=IDENTITY,
            owner_user_id=OWNER,
            task_id=row.id,
            source_proposal_id=None,
            now=now,
        )
    return row


def advancement_context(env, task: Task, advancement_id: str) -> dict:
    with env.db() as db:
        row = db.get(InboxAdvancement, advancement_id)
        action = db.get(InboxAction, row.action_id)
        return {
            "advancement_id": row.id,
            "action_id": action.id,
            "task_id": task.id,
            "request_id": row.request_id,
            "version": row.question_version,
            "expected_version": int(action.expected_version or row.question_version),
            "question": task.confirmation_question,
            "question_fixture_id": row.question_fixture_id,
            "materials": {"criteria_id": "C1"},
            "answer_value": "按已确认清单 C1 检查",
            "evidence_refs": ["criteria_id=C1"],
        }


def test_duplicate_external_event_is_idempotent(env) -> None:
    first = inject(env, "membership_alert", "E1")
    second = inject(env, "membership_alert", "E1", text="重复消息不应覆盖原文")
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["event_id"] == first["event_id"]
    with env.db() as db:
        rows = db.scalars(select(InboxEvent)).all()
        assert len(rows) == 1
        assert rows[0].text == "会员到期提醒没有发送，请排查"
    assert env.runtime.calls == []


def test_forged_owner_and_priority_are_rejected(env) -> None:
    client = client_for(env)
    for payload in (
        {"fixture_id": "membership_alert", "external_event_id": "E1", "owner": "attacker"},
        {"fixture_id": "membership_alert", "external_event_id": "E2", "priority": "P0"},
        {"fixture_id": "membership_alert", "external_event_id": "E3", "company_id": "other"},
    ):
        response = client.post("/api/v1/inbox/mock-events", json=payload)
        assert response.status_code == 422, response.text
    with env.db() as db:
        assert db.scalar(select(func.count(InboxEvent.id))) == 0


def test_ack_never_calls_cli(env) -> None:
    event = inject(env, "ack", "E_ack")
    assert event["priority"] == "IGNORE"
    assert event["status"] == "ignored"
    assert env.service.scan_once(IDENTITY, OWNER) is None
    assert env.runtime.calls == []


def test_p1_and_p2_use_waiting_durations(env) -> None:
    inject(env, "membership_alert", "E1")
    inject(env, "urgent_other", "E2", owner="other-owner")
    assert env.service.scan_once(IDENTITY, OWNER) is None
    env.clock[0] += timedelta(seconds=3599)
    assert env.service.scan_once(IDENTITY, OWNER) is None
    env.clock[0] += timedelta(seconds=1)
    p1 = env.service.scan_once(IDENTITY, OWNER)
    assert p1 is not None and p1.priority == "P1"
    assert env.service.scan_once(IDENTITY, "other-owner") is None
    env.clock[0] += timedelta(seconds=24 * 3600 - 3600)
    p2 = env.service.scan_once(IDENTITY, "other-owner")
    assert p2 is not None and p2.priority == "P2"


def test_fixed_batch_members_do_not_change_on_retry(env) -> None:
    inject(env, "membership_alert", "E1")
    inject(env, "repro_steps", "E2")
    inject(env, "test_reference", "E3")
    env.clock[0] += timedelta(hours=1)
    batch = env.service.scan_once(IDENTITY, OWNER)
    assert batch is not None
    members = batch_members(env, batch.id)
    assert len(members) == 3
    inject(env, "followup", "E4")
    with env.db() as db, db.begin():
        store.mark_batch_failure(
            db,
            cfg=env.config,
            identity_id=IDENTITY,
            owner_user_id=OWNER,
            batch_id=batch.id,
            attempt_no=1,
            error_code="runtime_failed",
            now=env.clock[0],
        )
        run = db.scalar(
            select(InboxBackgroundRun).where(InboxBackgroundRun.batch_id == batch.id)
        )
        run.status = "failed"
        run.cleanup_confirmed = True
        run.finished_at = env.clock[0]
    env.clock[0] += timedelta(seconds=61)
    retried = env.service.retry(IDENTITY, OWNER, batch.id)
    assert retried["batch_id"] == batch.id
    assert retried["active_attempt"] == 2
    assert batch_members(env, batch.id) == members


def test_six_dispositions_persist_work_objects(env) -> None:
    task = make_task(env)
    ids = [inject(env, "membership_alert", f"E{i}")["event_id"] for i in range(1, 7)]
    env.clock[0] += timedelta(hours=1)
    batch = env.service.scan_once(IDENTITY, OWNER)
    assert batch is not None
    proposals = [
        proposal("p1", "ignore", ids[0]),
        proposal("p2", "summary", ids[1]),
        proposal("p3", "notify", ids[2], {"title": "提醒负责人查看"}),
        proposal("p4", "human_todo", ids[3], {"title": "决定是否补偿", "detail": "需要人工决定"}),
        proposal("p5", "existing_task", ids[4], {"existing_task_id": task.id}),
        proposal(
            "p6",
            "task_candidate",
            ids[5],
            {
                "title": "修复会员提醒",
                "goal": "修复受控测试场景的提醒异常",
                "acceptance_criteria": "复现、修复并通过指定测试",
            },
        ),
    ]
    run_batch(env, batch.id, result_json(batch.id, ids, proposals))
    with env.db() as db:
        assert db.scalar(select(func.count(InboxProposal.id))) == 6
        assert db.scalar(select(InboxBatch.status).where(InboxBatch.id == batch.id)) == "completed"
        assert db.scalar(
            select(func.count()).select_from(InboxEvent).where(InboxEvent.status == "processed")
        ) == 6
        kinds = set(db.scalars(select(InboxWorkItem.kind)).all())
        assert {"summary", "notify", "human_todo", "task_link"} <= kinds
        assert "task" not in kinds
        draft = db.scalar(select(TaskDraftRecord))
        assert draft is not None and draft.source_kind == "inbox" and draft.session_id is None
        assert db.scalar(select(InboxTracking.task_id).where(InboxTracking.task_id == task.id)) == task.id


def test_invalid_schema_creates_no_work_objects(env) -> None:
    event_id = inject(env, "membership_alert", "E1")["event_id"]
    env.clock[0] += timedelta(hours=1)
    batch = env.service.scan_once(IDENTITY, OWNER)
    assert batch is not None
    bad = result_json(
        batch.id,
        [event_id],
        [proposal("p1", "task_candidate", event_id, {"title": "x", "goal": "y", "acceptance_criteria": "z", "auto": True})],
    )
    run_batch(env, batch.id, bad)
    with env.db() as db:
        assert db.scalar(select(func.count(InboxProposal.id))) == 0
        assert db.scalar(select(func.count(InboxWorkItem.id))) == 0
        assert db.scalar(select(InboxBatch.error_code).where(InboxBatch.id == batch.id)) == "invalid_result"
        assert db.scalar(select(func.count(TaskDraftRecord.id))) == 0


def test_confirm_replay_returns_same_task(env) -> None:
    event_id = inject(env, "membership_alert", "E1")["event_id"]
    env.clock[0] += timedelta(hours=1)
    batch = env.service.scan_once(IDENTITY, OWNER)
    payload = proposal(
        "p1",
        "task_candidate",
        event_id,
        {
            "title": "修复会员提醒",
            "goal": "修复受控测试场景的提醒异常",
            "acceptance_criteria": "复现、修复并通过指定测试",
        },
    )
    run_batch(env, batch.id, result_json(batch.id, [event_id], [payload]))
    with env.db() as db:
        proposal_id = db.scalar(select(InboxProposal.id))
        assert proposal_id is not None
    first = env.service.confirm(IDENTITY, OWNER, proposal_id)
    second = env.service.confirm(IDENTITY, OWNER, proposal_id)
    assert first["reused"] is False
    assert second["reused"] is True
    assert first["task_id"] == second["task_id"]
    with env.db() as db:
        assert db.scalar(select(func.count(Task.id))) == 1
        task = db.scalar(select(Task))
        assert task.source_proposal_id == proposal_id


def test_tracking_reflects_real_task_status_changes(env) -> None:
    task = waiting_task(env)
    env.service.sync_tracking(IDENTITY, OWNER)
    with env.db() as db:
        waiting = db.scalar(
            select(InboxWorkItem).where(
                InboxWorkItem.task_id == task.id, InboxWorkItem.kind == "task_waiting"
            )
        )
        assert waiting is not None and waiting.status == "open"
    env.clock[0] += timedelta(seconds=11)
    with env.db() as db, db.begin():
        row = db.get(Task, task.id)
        row.status = "succeeded"
        row.version = 2
        row.confirmation_request_id = None
    env.service.sync_tracking(IDENTITY, OWNER)
    with env.db() as db:
        statuses = dict(
            db.execute(
                select(InboxWorkItem.kind, InboxWorkItem.status).where(InboxWorkItem.task_id == task.id)
            ).all()
        )
        assert statuses["task_waiting"] == "obsolete"
        assert statuses["task_delivery"] == "open"


def test_default_advancement_policy_is_closed(env) -> None:
    waiting_task(env)
    env.service.sync_tracking(IDENTITY, OWNER)
    assert env.runtime.calls == []
    with env.db() as db:
        assert db.scalar(select(func.count(InboxAdvancement.id))) == 0
        assert db.scalar(select(func.count(InboxBackgroundRun.id))) == 0


def test_enabled_c1_mock_clarification_is_deterministic(env) -> None:
    task = waiting_task(env)
    with env.db() as db, db.begin():
        store.ensure_source(db, env.config, IDENTITY, OWNER)
    env.service.cfg = replace(env.service.cfg, advancement_enabled=True)
    env.service.sync_tracking(IDENTITY, OWNER)
    with env.db() as db:
        advancement = db.scalar(select(InboxAdvancement))
        assert advancement is not None
    context = advancement_context(env, task, advancement.id)
    env.runtime.responses.append(
        {
            "ok": True,
            "text": json.dumps(
                {
                    "action": "answer",
                    "request_id": "req-c1",
                    "evidence_refs": ["criteria_id=C1"],
                    "answer": "按已确认清单 C1 检查",
                    "reason": "registered fixture",
                },
                ensure_ascii=False,
            ),
        }
    )
    asyncio.run(env.service._run_advancement(IDENTITY, OWNER, advancement.id, context))
    with env.db() as db:
        updated = db.get(Task, task.id)
        assert updated.status == "queued"
        assert updated.version == 2
        assert updated.confirmation_answer == "按已确认清单 C1 检查"
        row = db.get(InboxAdvancement, advancement.id)
        assert row.status == "applied" and row.evidence_refs == ["criteria_id=C1"]


def test_human_race_or_version_change_is_obsolete(env) -> None:
    task = waiting_task(env)
    with env.db() as db, db.begin():
        store.ensure_source(db, env.config, IDENTITY, OWNER)
    env.service.cfg = replace(env.service.cfg, advancement_enabled=True)
    env.service.sync_tracking(IDENTITY, OWNER)
    with env.db() as db:
        advancement = db.scalar(select(InboxAdvancement))
    context = advancement_context(env, task, advancement.id)
    with env.db() as db, db.begin():
        db.get(Task, task.id).version = 2
    env.runtime.responses.append(
        {
            "ok": True,
            "text": json.dumps(
                {
                    "action": "answer",
                    "request_id": "req-c1",
                    "evidence_refs": ["criteria_id=C1"],
                    "answer": "按已确认清单 C1 检查",
                    "reason": "registered fixture",
                },
                ensure_ascii=False,
            ),
        }
    )
    asyncio.run(env.service._run_advancement(IDENTITY, OWNER, advancement.id, context))
    with env.db() as db:
        updated = db.get(Task, task.id)
        assert updated.status == "waiting_confirmation"
        assert db.get(InboxAdvancement, advancement.id).status == "obsolete"


def test_failed_analysis_retries_same_batch(env) -> None:
    inject(env, "membership_alert", "E1")
    env.clock[0] += timedelta(hours=1)
    batch = env.service.scan_once(IDENTITY, OWNER)
    run_batch(env, batch.id, {"ok": False, "error_category": "runtime_failed", "text": None})
    with env.db() as db:
        assert db.scalar(select(InboxBatch.status).where(InboxBatch.id == batch.id)) == "failed"
        assert db.scalar(select(InboxBatch.next_retry_at).where(InboxBatch.id == batch.id)) is not None
    env.clock[0] += timedelta(seconds=61)
    retried = env.service.retry(IDENTITY, OWNER, batch.id)
    assert retried["batch_id"] == batch.id
    assert retried["active_attempt"] == 2


def test_late_old_attempt_does_not_overwrite_completed_result(env) -> None:
    event_id = inject(env, "membership_alert", "E1")["event_id"]
    env.clock[0] += timedelta(hours=1)
    batch = env.service.scan_once(IDENTITY, OWNER)
    run_batch(env, batch.id, {"ok": False, "error_category": "runtime_failed", "text": None})
    env.clock[0] += timedelta(seconds=61)
    env.service.retry(IDENTITY, OWNER, batch.id)
    run_batch(
        env,
        batch.id,
        result_json(
            batch.id,
            [event_id],
            [proposal("p1", "summary", event_id)],
        ),
    )
    with env.db() as db, db.begin():
        old_run = db.scalar(
            select(InboxBackgroundRun).where(
                InboxBackgroundRun.batch_id == batch.id, InboxBackgroundRun.attempt_no == 1
            )
        )
        store.save_run_result(
            db,
            identity_id=IDENTITY,
            run_id=old_run.id,
            usage={"aggregation": "cumulative", "input_tokens": 999, "source": "mock-test"},
            status="failed",
            error_code="runtime_failed",
            cleanup_confirmed=True,
            finished_at=env.clock[0],
        )
        late = store.apply_result(
            db,
            cfg=env.config,
            identity_id=IDENTITY,
            owner_user_id=OWNER,
            batch_id=batch.id,
            attempt_no=1,
            summary="旧 attempt 不应覆盖",
            proposals=[proposal("late", "notify", event_id, {"title": "不应出现"})],
            now=env.clock[0],
        )
    assert late["replayed"] is True
    with env.db() as db:
        keys = set(db.scalars(select(InboxProposal.proposal_key)).all())
        assert keys == {"p1"}
        old = db.get(InboxBackgroundRun, old_run.id)
        assert old.input_tokens == 999
