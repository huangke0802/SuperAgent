from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.admission.contracts import (
    AdmissionRequest,
    AdmissionBlocked,
    RunKind,
)
from app.admission import service as admission_module
from app.admission.service import AdmissionService
from app.authz.guard import Principal
from app.chat import storage as chat_store
from app.chat.errors import ChatError
from app.chat.service import ChatService, chat_config_from
from app.chat.usage import UsageTotal
from app.core.config import settings
from app.cost import models as cm
from app.cost.service import CostService
from app.db import base, models, session as db_session
from app.db.ids import new_id
from app.db.models import (
    ChatMessage,
    ChatRun,
    CliEngine,
    CliInstallation,
    InboxBackgroundRun,
    InboxBatch,
)
from app.inbox.config import inbox_config_from
from app.inbox.service import InboxService
from app.runtime.config import runtime_config_from_settings
from app.runtime.contracts import FinalStatus, RunResult, RunState
from app.tasks.config import task_config_from
from app.tasks.service import TaskService

IDENTITY = "local-dev"
OWNER = "local-dev"


class FakeHandle:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.state = RunState.SUCCEEDED
        self.released = False

    async def events(self):  # noqa: ANN202
        if False:
            yield None

    async def wait(self) -> RunResult:
        now = datetime.now(timezone.utc)
        return RunResult(
            run_id=self.run_id,
            status=FinalStatus.SUCCEEDED,
            text="{}",
            started_at=now,
            ended_at=now,
            usage=None,
            cleanup_confirmed=True,
        )

    def release(self) -> None:
        self.released = True


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[object] = []

    async def submit(self, request):  # noqa: ANN001
        self.calls.append(request)
        return FakeHandle(f"runtime-{len(self.calls)}")


@pytest.fixture
def env(monkeypatch, tmp_path) -> SimpleNamespace:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    base.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    monkeypatch.setattr(settings, "auth_enabled", False)
    # The real config field is added by the integrator; patch the module's view
    # so this suite never depends on changing the shipped default.
    monkeypatch.setattr(
        admission_module, "settings", SimpleNamespace(cost_admission_enabled=True)
    )
    monkeypatch.setattr(settings, "runtime_workspace_root", str(tmp_path / "ws"))
    monkeypatch.setattr(settings, "inbox_mock_enabled", True)
    monkeypatch.setattr(settings, "inbox_auto_create_enabled", False)
    monkeypatch.setattr(settings, "inbox_advancement_enabled", False)

    now = models.utc_now()
    with factory() as db, db.begin():
        db.add(
            CliEngine(
                id=new_id(),
                key="mock",
                label="Mock",
                program="mock",
                install_command="",
                version_command="",
                config_home_env="",
                config_dir="",
                headless_template="",
                output_format="json",
                supports_resume=False,
                adapter="mock",
                active=True,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            CliInstallation(
                id=new_id(),
                cli_key="mock",
                installed=True,
                version="1.0",
                checked_at=now,
                last_error=None,
            )
        )
    cost = CostService(factory)
    admission = AdmissionService(cost)
    principal = Principal(
        company_id=IDENTITY, user_id=OWNER, company_role="admin"
    )
    yield SimpleNamespace(
        engine=engine,
        db=factory,
        cost=cost,
        admission=admission,
        principal=principal,
        clock=now,
        tmp_path=tmp_path,
    )
    engine.dispose()


def make_candidate(env, *, task_types: tuple[str, ...] = ("chat", "inbox_analysis", "inbox_advancement")) -> dict:
    return env.cost.create_candidate(
        env.principal,
        {
            "cli_id": "mock",
            "model_id": "m-standard",
            "tier": "standard",
            "task_types": list(task_types),
            "priority": 0,
            "supports_model_pin": True,
            "enabled": True,
        },
    )["candidate"]


def set_quota(env, *, monthly_limit: int) -> None:
    env.cost.update_quota(
        env.principal,
        OWNER,
        {"unlimited": False, "monthly_limit": monthly_limit, "timezone": "UTC"},
    )


def admission_request(run_id: str, *, run_kind: RunKind = RunKind.CHAT) -> AdmissionRequest:
    return AdmissionRequest(
        principal=Principal(company_id=IDENTITY, user_id=OWNER, company_role="admin"),
        run_kind=run_kind,
        platform_run_id=run_id,
        text="这是一段正常输入",
        request_id=run_id,
    )


def make_chat_service(env) -> tuple[ChatService, str]:
    cfg = chat_config_from(settings, runtime_config_from_settings(settings))
    with env.db() as db, db.begin():
        session = chat_store.create_session(db, cfg)
    return ChatService(cfg, FakeRuntime(), admission=env.admission), session.id


def make_inbox_service(env) -> InboxService:
    config = runtime_config_from_settings(settings)
    cfg = replace(
        inbox_config_from(settings, config),
        p1_waiting_duration=0.0,
        p2_waiting_duration=0.0,
    )
    tasks = TaskService(task_config_from(settings, config), None, watchdog_enabled=False)
    service = InboxService(
        cfg,
        FakeRuntime(),
        tasks,
        clock=lambda: env.clock + timedelta(seconds=1),
        admission=env.admission,
    )
    service._spawn = lambda coroutine, name: coroutine.close()  # type: ignore[method-assign]
    return service


def test_sensitive_chat_input_is_rejected_before_any_message_or_run(env) -> None:
    service, session_id = make_chat_service(env)
    with pytest.raises(ChatError) as exc:
        asyncio.run(service.send(session_id, "api_key=sk-fixed-test-value", None))
    assert exc.value.code == "SENSITIVE_INPUT"
    with env.db() as db:
        assert db.scalar(select(func.count()).select_from(ChatMessage)) == 0
        assert db.scalar(select(func.count()).select_from(ChatRun)) == 0


def test_admit_returns_one_route_and_one_idempotent_reservation(env) -> None:
    make_candidate(env)
    request = admission_request("run-repeat")
    first = env.admission.admit(request)
    second = env.admission.admit(request)

    assert first.route is not None and first.reservation is not None
    assert first.route["run_id"] == "run-repeat"
    assert first.route["selected_model"] == "m-standard"
    assert first.reservation["run_kind"] == "chat"
    assert first.reservation["amount"] == 4000
    assert second.reservation["reservation_id"] == first.reservation["reservation_id"]
    with env.db() as db:
        assert db.scalar(select(func.count()).select_from(cm.CostReservation)) == 1
        quota = db.scalar(
            select(cm.EmployeeMonthQuota).where(cm.EmployeeMonthQuota.user_id == OWNER)
        )
        assert quota is not None and quota.reserved_tokens == 4000


def test_finalize_settles_a_reservation_only_once(env) -> None:
    make_candidate(env)
    member = Principal(company_id=IDENTITY, user_id=OWNER, company_role="member")
    request = AdmissionRequest(
        principal=member,
        run_kind=RunKind.CHAT,
        platform_run_id="run-finalize",
        text="这是一段正常输入",
        request_id="run-finalize",
    )
    decision = env.admission.admit(request)
    reservation_id = decision.reservation["reservation_id"]
    payload = {
        "action": "settle",
        "reason": "runtime_usage_reported",
        "settled_tokens": 123,
    }
    first = env.admission.finalize(member, reservation_id, payload)
    again = env.admission.finalize(member, reservation_id, payload)

    assert (
        first["reservation"]["reservation_id"]
        == again["reservation"]["reservation_id"]
        == reservation_id
    )
    with env.db() as db:
        row = db.get(cm.CostReservation, reservation_id)
        assert row is not None
        assert row.status == "settled" and row.final_tokens == 123
        assert db.scalar(select(func.count()).select_from(cm.CostReservation)) == 1
        assert db.scalar(select(func.count()).select_from(cm.CostAuditLog)) >= 1


def test_disabled_admission_still_checks_text_but_skips_route_and_reservation(
    env, monkeypatch
) -> None:
    monkeypatch.setattr(
        admission_module, "settings", SimpleNamespace(cost_admission_enabled=False)
    )
    with pytest.raises(AdmissionBlocked) as exc:
        env.admission.check_text("token=abcdef123456")
    assert exc.value.code == "SENSITIVE_INPUT"

    decision = env.admission.admit(admission_request("run-disabled"))
    assert decision.disabled
    assert decision.route is None and decision.reservation is None
    with env.db() as db:
        assert db.scalar(select(func.count()).select_from(cm.CostReservation)) == 0


def test_inbox_analysis_blocked_without_candidate_does_not_submit_or_bump_attempt(env) -> None:
    service = make_inbox_service(env)
    service.inject_mock_event(
        IDENTITY,
        OWNER,
        {
            "fixture_id": "membership_alert",
            "external_event_id": "e-no-candidate",
            "text": "会员到期提醒没有发送，请排查",
        },
    )
    batch = service.scan_once(IDENTITY, OWNER)
    assert batch is not None
    asyncio.run(service._run_batch(IDENTITY, OWNER, batch.id))

    assert service.runtime.calls == []
    with env.db() as db:
        stored = db.get(InboxBatch, batch.id)
        assert stored is not None
        assert stored.active_attempt == 1 and stored.attempt_count == 1
        assert stored.error_code == "no_candidate"
        assert (
            db.scalar(
                select(func.count())
                .select_from(InboxBackgroundRun)
                .where(InboxBackgroundRun.batch_id == batch.id)
            )
            == 1
        )


def test_inbox_analysis_blocked_by_quota_keeps_batch_unsubmitted(env) -> None:
    make_candidate(env, task_types=("inbox_analysis",))
    set_quota(env, monthly_limit=1)
    service = make_inbox_service(env)
    service.inject_mock_event(
        IDENTITY,
        OWNER,
        {
            "fixture_id": "membership_alert",
            "external_event_id": "e-quota",
            "text": "会员到期提醒没有发送，请排查",
        },
    )
    batch = service.scan_once(IDENTITY, OWNER)
    assert batch is not None
    asyncio.run(service._run_batch(IDENTITY, OWNER, batch.id))

    assert service.runtime.calls == []
    with env.db() as db:
        stored = db.get(InboxBatch, batch.id)
        assert stored is not None and stored.error_code == "quota_exceeded"
        assert stored.active_attempt == 1
        assert db.scalar(select(func.count()).select_from(cm.CostReservation)) == 0


def test_settlement_payload_keeps_unknown_usage_unsettled() -> None:
    usage = UsageTotal(aggregation="unknown")
    payload = AdmissionService.settlement_payload(usage, status="failed", error_code="cli_error")
    assert payload == {"action": "unknown", "reason": "usage_reported_incompletely"}

    reported = UsageTotal(
        aggregation="cumulative",
        input_tokens=100,
        output_tokens=20,
        source="mock-test",
    )
    assert AdmissionService.settlement_payload(reported, status="succeeded") == {
        "action": "settle",
        "reason": "runtime_usage_reported",
        "settled_tokens": 120,
    }
