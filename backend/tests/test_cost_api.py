from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import cost as cost_routes
from app.authz.guard import Principal
from app.cost import models as cm
from app.cost.service import CostService
from app.core.config import settings
from app.db import base, models, session as db_session
from app.db.ids import new_id
from app.main import create_app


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
    monkeypatch.setattr(settings, "auth_enabled", False)
    service = CostService(factory)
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
    auth = {
        "user_id": "u1",
        "company_id": "c1",
        "identity_id": "local-dev",
        "is_admin": True,
    }
    app = create_app(chat_enabled=False)
    app.include_router(cost_routes.router)
    app.state.cost = service

    @app.middleware("http")
    async def inject_auth(request, call_next):  # noqa: ANN001, ANN202
        request.state.auth_data = auth
        return await call_next(request)

    yield SimpleNamespace(
        engine=engine,
        db=factory,
        service=service,
        client=TestClient(app),
        auth=auth,
    )
    engine.dispose()


def body_of(response) -> dict:  # noqa: ANN001
    return response.json()["data"]


def create_candidate(env, *, model: str = "m1") -> str:
    created = env.service.create_candidate(
        principal(),
        {
            "cli_id": "mock",
            "model_id": model,
            "tier": "standard",
            "task_types": ["chat", "task"],
            "priority": 0,
            "supports_model_pin": True,
            "enabled": True,
        },
    )
    return created["candidate"]["candidate_id"]


def reserve_one(env) -> dict:
    env.service.update_quota(principal(), "u1", {"unlimited": False, "monthly_limit": 100})
    env.service.reserve(principal(), run_kind="task", platform_run_id="r1", amount=40)
    return env.service.list_reservations(principal())["reservations"][0]


def test_non_admin_cannot_read_candidate_endpoints(env) -> None:
    env.auth["is_admin"] = False
    response = env.client.get("/api/v1/cost/candidates")
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"


def test_candidate_payload_uses_frontend_field_names(env) -> None:
    payload = {
        "cli_id": "mock",
        "model_id": "api-model",
        "tier": "standard",
        "task_types": ["chat"],
        "priority": 3,
        "supports_model_pin": True,
        "data_scope": "company",
        "compatibility": {"local_config": "ok"},
    }
    created = env.client.post("/api/v1/cost/candidates", json=payload)
    assert created.status_code == 200
    candidate = body_of(created)["candidate"]
    assert candidate["candidate_id"]
    assert candidate["priority"] == 3
    assert candidate["supports_model_pin"] is True
    assert candidate["compatibility"]["local_config"] == "ok"
    listed = env.client.get("/api/v1/cost/candidates")
    assert listed.status_code == 200
    assert listed.json()["data"]["candidates"][0]["candidate_id"] == candidate["candidate_id"]


def test_price_history_uses_price_id_and_append_only_versions(env) -> None:
    candidate_id = create_candidate(env)
    payload = {
        "candidate_id": candidate_id,
        "currency": "CNY",
        "input_price": 0.000001,
        "output_price": 0.000002,
        "cache_price": 0.0000005,
        "unit": "token",
        "effective_at": "2026-12-09T00:00:00Z",
        "source": "管理员录入",
    }
    first = env.client.post("/api/v1/cost/prices", json=payload)
    assert first.status_code == 200
    price = body_of(first)["price"]
    assert price["price_id"]
    assert price["version"] == 1
    assert price["cache_price"] == pytest.approx(0.0000005)
    second = env.client.post("/api/v1/cost/prices", json=payload)
    assert body_of(second)["price"]["version"] == 2
    listed = env.client.get(f"/api/v1/cost/prices?candidate_id={candidate_id}")
    assert len(listed.json()["data"]["prices"]) == 2


def test_rule_patch_accepts_frontend_fields(env) -> None:
    candidate_id = create_candidate(env)
    response = env.client.patch(
        "/api/v1/cost/rules/chat",
        json={
            "candidate_ids": [candidate_id],
            "strategy": "standard",
            "enabled": True,
        },
    )
    assert response.status_code == 200
    rule = body_of(response)["rule"]
    assert rule["task_type"] == "chat"
    assert rule["candidate_ids"] == [candidate_id]
    assert rule["strategy"] == "standard"
    assert rule["enabled"] is True
    assert env.client.get("/api/v1/cost/rules").json()["data"]["rules"][0]["task_type"] == "chat"


def test_zero_limit_is_finite_for_employee_quota(env) -> None:
    response = env.client.patch(
        "/api/v1/cost/quotas/u1",
        json={"monthly_limit": 0, "unlimited": False, "timezone": "UTC"},
    )
    assert response.status_code == 200
    assert body_of(response)["quota"]["unlimited"] is False
    env.auth["is_admin"] = False
    mine = env.client.get("/api/v1/cost/quotas/me")
    assert mine.status_code == 200
    quota = body_of(mine)["quota"]
    assert quota["monthly_limit"] == 0
    assert quota["unlimited"] is False
    assert quota["timezone"] == "UTC"


def test_reconcile_accepts_exact_frontend_payload_and_replays(env) -> None:
    reservation = reserve_one(env)
    payload = {
        "action": "settle",
        "reason": "收到可信最终用量",
        "settled_tokens": 30,
        "reservation_version": reservation["version"],
        "request_id": "req-api-settle",
    }
    first = env.client.post(
        f"/api/v1/cost/reservations/{reservation['reservation_id']}/reconcile", json=payload
    )
    assert first.status_code == 200
    data = body_of(first)
    assert "reservation" in data
    assert data["reservation"]["reservation_id"] == reservation["reservation_id"]
    assert data["reservation"]["settled_tokens"] == 30
    assert data["reservation"]["reused"] is False

    replay = env.client.post(
        f"/api/v1/cost/reservations/{reservation['reservation_id']}/reconcile", json=payload
    )
    assert replay.status_code == 200
    again = body_of(replay)["reservation"]
    assert again["reservation_id"] == reservation["reservation_id"]
    assert again["reused"] is True
    with env.db() as db:
        quota = db.scalar(select(cm.EmployeeMonthQuota))
        assert quota.settled_tokens == 30
        assert quota.reserved_tokens == 10


def test_settle_requires_trusted_final_tokens(env) -> None:
    reservation = reserve_one(env)
    response = env.client.post(
        f"/api/v1/cost/reservations/{reservation['reservation_id']}/reconcile",
        json={"action": "settle", "reason": "没有最终用量", "settled_tokens": None},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_release_requires_evidence_marker(env) -> None:
    reservation = reserve_one(env)
    response = env.client.post(
        f"/api/v1/cost/reservations/{reservation['reservation_id']}/reconcile",
        json={"action": "release", "reason": ""},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_usage_preserves_unknown_values(env) -> None:
    detail = env.service.record_usage_component(
        principal(),
        {
            "run_id": "run-api",
            "run_kind": "task",
            "user_id": "u1",
            "reported_model": "m1",
            "raw_input": None,
            "raw_output": None,
        },
    )
    assert detail["run_id"] == "run-api"
    with env.db() as db, db.begin():
        db.add(
            models.ChatUsage(
                run_id="run-api",
                cli="mock",
                model="m1",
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
    response = env.client.get("/api/v1/cost/usage?user_id=u1")
    assert response.status_code == 200
    result = body_of(response)
    assert result["usage"][0]["input_tokens"] is None
    assert result["usage"][0]["total_tokens"] is None
    assert result["usage"][0]["unknown"] is True


def test_audit_query_returns_event_id_and_actor(env) -> None:
    fake_secret = "token=abcdefghijklmnop"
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
    response = env.client.get("/api/v1/cost/audit?action=cost_test")
    assert response.status_code == 200
    event = body_of(response)["events"][0]
    assert event["event_id"]
    assert event["actor"] == "u1"
    assert fake_secret not in event["detail"]


def test_sensitive_input_is_rejected_before_persistence(env) -> None:
    response = env.client.post(
        "/api/v1/cost/candidates",
        json={
            "cli_id": "mock",
            "model_id": "bad",
            "task_types": [],
            "description": "token=abcdefghijklmnop",
        },
    )
    assert response.status_code == 422
    assert response.json()["code"] == "SENSITIVE_INPUT"
    with env.db() as db:
        assert db.scalar(select(cm.CostModelCandidate).where(cm.CostModelCandidate.model_id == "bad")) is None


def test_cross_company_candidate_data_is_not_visible(env) -> None:
    create_candidate(env)
    env.auth["company_id"] = "c2"
    listed = env.client.get("/api/v1/cost/candidates")
    assert listed.status_code == 200
    assert listed.json()["data"]["candidates"] == []
    patched = env.client.patch("/api/v1/cost/candidates/not-mine", json={"tier": "high"})
    assert patched.status_code == 404
    assert patched.json()["code"] == "NOT_FOUND"
