"""Section 15 cost governance tables.

All rows are company scoped. Monetary values and unit prices use Decimal via
SQLAlchemy Numeric; timestamps are UTC-aware. Usage itself continues to live in
``chat_usage`` / ``task_usage``; ``cost_usage_details`` only stores the safe
component breakdown and attribution needed by this module.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

_TS = DateTime(timezone=True)
_TEXT = Text().with_variant(mysql.MEDIUMTEXT(), "mysql")
_MONEY = Numeric(24, 12)


class CostModelCandidate(Base):
    __tablename__ = "cost_model_candidates"
    __table_args__ = (
        UniqueConstraint("company_id", "cli_id", "model_id", name="uq_cost_candidates_scope"),
        Index("ix_cost_candidates_company", "company_id", "enabled", "rank", "id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    cli_id: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(191), nullable=False)
    description: Mapped[str] = mapped_column(_TEXT, nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tier: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    task_types: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    supports_model_selection: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    data_scope: Mapped[str] = mapped_column(String(32), nullable=False, default="company")
    compatibility: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class CostPriceVersion(Base):
    __tablename__ = "cost_price_versions"
    __table_args__ = (
        UniqueConstraint("company_id", "candidate_id", "version", name="uq_cost_prices_version"),
        Index("ix_cost_prices_candidate", "company_id", "candidate_id", "effective_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_id: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="token")
    input_price: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    output_price: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    cache_read_price: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    cache_write_price: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    cache_read_in_input: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    cache_write_in_input: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_in_output: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    field_version: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    source: Mapped[str] = mapped_column(_TEXT, nullable=False, default="")
    effective_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class CostRoutingRule(Base):
    __tablename__ = "cost_routing_rules"
    __table_args__ = (
        UniqueConstraint("company_id", "task_type", name="uq_cost_rules_task_type"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False)
    default_tier: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    allowed_tiers: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    default_chat_candidate_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    allow_user_selection: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    candidate_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    strategy: Mapped[str] = mapped_column(String(32), nullable=False, default="standard")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    rule_version: Mapped[str] = mapped_column(String(32), nullable=False, default="rule-1")
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class CostRoutingDecision(Base):
    __tablename__ = "cost_routing_decisions"
    __table_args__ = (UniqueConstraint("company_id", "run_id", name="uq_cost_decisions_run"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False)
    candidate_snapshot: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    excluded: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    selected_cli: Mapped[str | None] = mapped_column(String(32), nullable=True)
    selected_model: Mapped[str | None] = mapped_column(String(191), nullable=True)
    tier: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_version: Mapped[str] = mapped_column(String(32), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class EmployeeMonthQuota(Base):
    __tablename__ = "cost_employee_quotas"
    __table_args__ = (
        UniqueConstraint("company_id", "user_id", "period_start", name="uq_cost_quota_period"),
        Index("ix_cost_quota_user", "company_id", "user_id", "period_start"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    period_start: Mapped[datetime] = mapped_column(_TS, nullable=False)
    period_end: Mapped[datetime] = mapped_column(_TS, nullable=False)
    timezone_name: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    monthly_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    unlimited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    configured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    settled_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    unsettled_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class CostReservation(Base):
    __tablename__ = "cost_reservations"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "run_kind", "platform_run_id", name="uq_cost_reservation_run"
        ),
        Index("ix_cost_reservations_company", "company_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    platform_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    period_start: Mapped[datetime] = mapped_column(_TS, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="reserved")
    final_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    over_budget: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str] = mapped_column(_TEXT, nullable=False, default="")
    terminal_at: Mapped[datetime | None] = mapped_column(_TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class CostAuditLog(Base):
    __tablename__ = "cost_audit_logs"
    __table_args__ = (Index("ix_cost_audit_company", "company_id", "created_at", "id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    object_type: Mapped[str] = mapped_column(String(32), nullable=False)
    object_id: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[str] = mapped_column(String(16), nullable=False, default="success")
    detail: Mapped[str] = mapped_column(_TEXT, nullable=False, default="")
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class UsageBaseline(Base):
    __tablename__ = "cost_usage_baselines"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "actor_user_id",
            "cli_key",
            "session_ref",
            "metric_version",
            name="uq_cost_baseline_scope",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    cli_key: Mapped[str] = mapped_column(String(32), nullable=False)
    session_ref: Mapped[str] = mapped_column(String(191), nullable=False)
    metric_version: Mapped[str] = mapped_column(String(32), nullable=False, default="v1")
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class CostUsageDetail(Base):
    __tablename__ = "cost_usage_details"
    __table_args__ = (
        UniqueConstraint("company_id", "run_id", "component", name="uq_cost_usage_component"),
        Index("ix_cost_usage_company", "company_id", "created_at", "reported_model"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    run_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="task")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    requested_model: Mapped[str | None] = mapped_column(String(191), nullable=True)
    reported_model: Mapped[str | None] = mapped_column(String(191), nullable=True)
    component: Mapped[str] = mapped_column(String(32), nullable=False, default="main")
    coverage: Mapped[str] = mapped_column(String(16), nullable=False, default="partial")
    raw_input: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    raw_output: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    raw_cache_read: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    raw_cache_write: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    normalized_input: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    normalized_output: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    estimated_cost: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
