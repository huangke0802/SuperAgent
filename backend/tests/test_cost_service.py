from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.authz.guard import Principal
from app.cost import models as cm
from app.cost.errors import CostError
from app.cost.redaction import safe_detail
from app.cost.service import CostService
from app.db import base, models, session as db_session
from app.db.ids import new_id


def principal(*, admin: bool = True, company: str = "c1", user: str = "u1") -> Principal:
    return Principal(
        company_id=company,
        user_id=user,
        company_role="admin" if admin else "member",
    )


@pytest.fixture
def env(monkeypatch) -> SimpleNamespace:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    base.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    now = models.utc_now()
    with factory() as db, db.begin():
        db.add(
            models.CliEngine(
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
            models.CliInstallation(
                id=new_id(),
                cli_key="mock",
                installed=True,
                version="1.0",
                checked_at=now,
                last_error=None,
            )
        )
    yield SimpleNamespace(engine=engine, db=factory, service=CostService(factory))
    engine.dispose()


def code_of(error: CostError) -> str:
    return error.code


def make_candidate(env, *, company="c1", cli="mock", model="m-standard", tier="standard") -> dict:
    created = env.service.create_candidate(
        principal(company=company),
        {
            "cli_id": cli,
            "model_id": model,
            "tier": tier,
            "task_types": ["chat", "task", "new_type"],
            "priority": 0,
            "supports_model_pin": True,
            "enabled": True,
        },
    )
    return created["candidate"]


def test_non_admin_cannot_manage_cost(env) -> None:
    with pytest.raises(CostError) as exc:
        env.service.list_candidates(principal(admin=False))
    assert code_of(exc.value) == "FORBIDDEN"
    assert exc.value.status_code == 403


def test_company_isolation_for_candidates(env) -> None:
    make_candidate(env, company="c1")
    assert env.service.list_candidates(principal(company="c2"))["candidates"] == []
    with pytest.raises(CostError) as exc:
        env.service.route(principal(company="c2"), task_type="chat")
    assert code_of(exc.value) == "NO_CANDIDATE"


def test_candidate_compatibility_requires_registered_cli_and_local_check(env) -> None:
    with pytest.raises(CostError) as exc:
        env.service.create_candidate(
            principal(), {"cli_id": "unknown", "model_id": "m", "task_types": []}
        )
    assert code_of(exc.value) == "NO_CANDIDATE"

    with env.db() as db, db.begin():
        db.query(models.CliInstallation).filter(models.CliInstallation.cli_key == "mock").delete()
    with pytest.raises(CostError) as exc:
        env.service.create_candidate(
            principal(), {"cli_id": "mock", "model_id": "m", "enabled": True, "task_types": []}
        )
    assert code_of(exc.value) == "NO_CANDIDATE"
    # No paid probe is made; validation uses only local configuration rows.


def test_price_versions_are_append_only(env) -> None:
    candidate = make_candidate(env)
    first = env.service.create_price(
        principal(),
        {
            "candidate_id": candidate["candidate_id"],
            "currency": "CNY",
            "unit": "token",
            "input_price": "0.000001",
            "output_price": "0.000002",
            "cache_price": "0.0000005",
            "field_version": "v1",
            "source": "管理员录入",
        },
    )["price"]
    second = env.service.create_price(
        principal(),
        {
            "candidate_id": candidate["candidate_id"],
            "currency": "CNY",
            "unit": "token",
            "input_price": "0.000003",
            "output_price": "0.000004",
        },
    )["price"]
    assert first["version"] == 1 and second["version"] == 2
    assert first["price_id"] != second["price_id"]
    assert not hasattr(env.service, "update_price")


def test_pin_outside_allowed_set_is_rejected(env) -> None:
    candidate = make_candidate(env)
    env.service.update_rule(
        principal(),
        "chat",
        {"default_tier": "standard", "allowed_tiers": ["standard"], "allow_user_selection": False},
    )
    with pytest.raises(CostError) as exc:
        env.service.route(
            principal(), task_type="chat", requested_model=candidate["candidate_id"]
        )
    assert code_of(exc.value) == "FORBIDDEN"


def test_tier_selection_and_unknown_task_type_never_default_economy(env) -> None:
    make_candidate(env, model="m-economy", tier="economy")
    standard = make_candidate(env, model="m-standard", tier="standard")
    make_candidate(env, model="m-high", tier="high")
    env.service.update_rule(
        principal(), "chat", {"default_tier": "standard", "allowed_tiers": ["standard", "high"]}
    )
    chosen = env.service.route(principal(), task_type="chat", run_id="run-chat")
    assert chosen["selected_model"] == standard["model_id"]
    assert chosen["reason_code"] == "RULE_TIER_CANDIDATE"

    unknown = env.service.route(principal(), task_type="new_type", run_id="run-new")
    assert unknown["selected_model"] == standard["model_id"]
    assert unknown["rule_version"] == "default-1"


def test_duplicate_reservation_deducts_once(env) -> None:
    env.service.update_quota(principal(), "u1", {"unlimited": False, "monthly_limit": 100})
    first = env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=80)
    second = env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=80)
    assert second["reused"] is True
    assert first["reservation"]["reservation_id"] == second["reservation"]["reservation_id"]
    with env.db() as db:
        quota = db.scalar(select(cm.EmployeeMonthQuota))
        assert quota.reserved_tokens == 80
        assert quota.unsettled_count == 1


def test_quota_exceeded_rejects_new_run(env) -> None:
    env.service.update_quota(principal(), "u1", {"unlimited": False, "monthly_limit": 100})
    env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=80)
    with pytest.raises(CostError) as exc:
        env.service.reserve(principal(), run_kind="chat", platform_run_id="r2", amount=30)
    assert code_of(exc.value) == "QUOTA_EXCEEDED"


def test_repeated_terminal_settlement_only_counts_once(env) -> None:
    env.service.update_quota(principal(), "u1", {"unlimited": False, "monthly_limit": 100})
    env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=40)
    reservation = env.service.list_reservations(principal())["reservations"][0]
    payload = {
        "action": "settle",
        "reason": "收到可信最终用量",
        "settled_tokens": 30,
        "reservation_version": reservation["version"],
        "request_id": "req-settle",
    }
    first = env.service.reconcile(principal(), reservation["reservation_id"], payload)
    second = env.service.reconcile(principal(), reservation["reservation_id"], payload)
    assert first["reservation"]["settled_tokens"] == 30
    assert second["reservation"]["reused"] is True
    with env.db() as db:
        quota = db.scalar(select(cm.EmployeeMonthQuota))
        assert quota.settled_tokens == 30
        assert quota.reserved_tokens == 10


def test_unknown_usage_is_not_zero(env) -> None:
    env.service.update_quota(principal(), "u1", {"unlimited": False, "monthly_limit": 100})
    env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=40)
    reservation = env.service.list_reservations(principal())["reservations"][0]
    result = env.service.reconcile(
        principal(),
        reservation["reservation_id"],
        {"action": "unknown", "reason": "进程失联，保留预留待核查", "request_id": "req-unknown"},
    )
    assert result["reservation"]["status"] == "unknown"
    with env.db() as db:
        quota = db.scalar(select(cm.EmployeeMonthQuota))
        assert quota.settled_tokens == 0
        assert quota.reserved_tokens == 40


def test_actual_usage_over_reservation_is_recorded_and_blocks_new_runs(env) -> None:
    env.service.update_quota(principal(), "u1", {"unlimited": False, "monthly_limit": 100})
    env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=40)
    reservation = env.service.list_reservations(principal())["reservations"][0]
    env.service.reconcile(
        principal(),
        reservation["reservation_id"],
        {
            "action": "settle",
            "reason": "实际用量超过预留",
            "settled_tokens": 60,
            "reservation_version": reservation["version"],
            "request_id": "req-over",
        },
    )
    with pytest.raises(CostError) as exc:
        env.service.reserve(principal(), run_kind="task", platform_run_id="r2", amount=45)
    assert code_of(exc.value) == "QUOTA_EXCEEDED"
    with env.db() as db:
        quota = db.scalar(select(cm.EmployeeMonthQuota))
        assert quota.settled_tokens == 60
        assert quota.reserved_tokens == 0


def test_audit_is_redacted_and_sensitive_input_is_rejected_before_persistence(env) -> None:
    fake_secret = "token=abcdefghijklmnop"
    with pytest.raises(CostError) as exc:
        env.service.create_candidate(
            principal(),
            {"cli_id": "mock", "model_id": "bad", "description": fake_secret, "task_types": []},
        )
    assert code_of(exc.value) == "SENSITIVE_INPUT"
    with env.db() as db:
        assert db.scalar(select(func.count()).select_from(cm.CostModelCandidate)) == 0
        assert db.scalar(select(func.count()).select_from(cm.CostAuditLog)) == 0

    with env.db() as db, db.begin():
        env.service._audit(
            db,
            principal(),
            action="cost_test",
            object_type="candidate",
            object_id="x",
            detail={"text": fake_secret},
            request_id="req-audit",
        )
    events = env.service.audit(principal())["events"]
    assert fake_secret not in events[0]["detail"]
    assert "REDACTED" in events[0]["detail"]
    assert safe_detail(fake_secret).startswith("len=")


def test_conflict_action_marks_dispute_without_second_deduction(env) -> None:
    env.service.update_quota(principal(), "u1", {"unlimited": False, "monthly_limit": 100})
    env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=40)
    reservation = env.service.list_reservations(principal())["reservations"][0]
    result = env.service.reconcile(
        principal(),
        reservation["reservation_id"],
        {
            "action": "conflict",
            "reason": "迟到终态与人工输入数值矛盾",
            "reservation_version": reservation["version"],
            "request_id": "req-conflict",
        },
    )
    assert result["reservation"]["status"] == "conflict"
    with env.db() as db:
        quota = db.scalar(select(cm.EmployeeMonthQuota))
        assert quota.settled_tokens == 0
        assert quota.reserved_tokens == 40


def test_zero_limit_is_finite_not_unlimited(env) -> None:
    quota = env.service.update_quota(
        principal(), "u1", {"unlimited": False, "monthly_limit": 0}
    )["quota"]
    assert quota["unlimited"] is False
    assert quota["monthly_limit"] == 0
    with pytest.raises(CostError) as exc:
        env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=1)
    assert code_of(exc.value) == "QUOTA_EXCEEDED"


def test_usage_summary_preserves_unknown_tokens(env) -> None:
    detail = env.service.record_usage_component(
        principal(),
        {
            "run_id": "run-u1",
            "run_kind": "task",
            "user_id": "u1",
            "reported_model": "m-standard",
            "raw_input": None,
            "raw_output": None,
        },
    )
    assert detail["run_id"] == "run-u1"
    with env.db() as db, db.begin():
        db.add(
            models.ChatUsage(
                run_id="run-u1",
                cli="mock",
                model="m-standard",
                aggregation="unknown",
                input_tokens=None,
                output_tokens=None,
                cache_read_tokens=None,
                cache_write_tokens=None,
                source=None,
                cost=None,
                currency=None,
                cost_source=None,
                is_estimated=False,
                price_source=None,
                price_version=None,
            )
        )
    result = env.service.usage(principal())
    entry = result["usage"][0]
    assert entry["input_tokens"] is None
    assert entry["total_tokens"] is None
    assert entry["unknown"] is True
    assert result["summary"]["input_tokens"]["unknown_count"] == 1


def test_timezone_aware_timestamps(env) -> None:
    quota = env.service.update_quota(
        principal(), "u1", {"unlimited": True, "timezone": "UTC"}
    )["quota"]
    parsed = datetime.fromisoformat(quota["period_start"])
    assert parsed.tzinfo is not None
