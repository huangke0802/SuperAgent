"""Database access for section 15 cost governance.

Functions accept an open SQLAlchemy session and never commit. The service owns
transactions, authorization and audit writes.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m


def candidate_by_id(db: Session, company_id: str, candidate_id: str) -> m.CostModelCandidate | None:
    return db.scalar(
        select(m.CostModelCandidate).where(
            m.CostModelCandidate.company_id == company_id,
            m.CostModelCandidate.id == candidate_id,
        )
    )


def candidate_by_model(
    db: Session, company_id: str, cli_id: str, model_id: str
) -> m.CostModelCandidate | None:
    return db.scalar(
        select(m.CostModelCandidate).where(
            m.CostModelCandidate.company_id == company_id,
            m.CostModelCandidate.cli_id == cli_id,
            m.CostModelCandidate.model_id == model_id,
        )
    )


def candidates(db: Session, company_id: str) -> list[m.CostModelCandidate]:
    return list(
        db.scalars(
            select(m.CostModelCandidate)
            .where(m.CostModelCandidate.company_id == company_id)
            .order_by(m.CostModelCandidate.rank, m.CostModelCandidate.id)
        ).all()
    )


def prices(
    db: Session, company_id: str, candidate_id: str | None = None
) -> list[m.CostPriceVersion]:
    statement = select(m.CostPriceVersion).where(m.CostPriceVersion.company_id == company_id)
    if candidate_id:
        statement = statement.where(m.CostPriceVersion.candidate_id == candidate_id)
    return list(
        db.scalars(statement.order_by(m.CostPriceVersion.effective_at, m.CostPriceVersion.version)).all()
    )


def latest_price(
    db: Session, company_id: str, model_id: str, *, at: datetime | None = None
) -> m.CostPriceVersion | None:
    statement = (
        select(m.CostPriceVersion)
        .join(
            m.CostModelCandidate,
            m.CostPriceVersion.candidate_id == m.CostModelCandidate.id,
        )
        .where(
            m.CostPriceVersion.company_id == company_id,
            m.CostModelCandidate.model_id == model_id,
        )
    )
    if at is not None:
        statement = statement.where(m.CostPriceVersion.effective_at <= at)
    return db.scalars(statement.order_by(m.CostPriceVersion.effective_at.desc(), m.CostPriceVersion.version.desc())).first()


def rules(db: Session, company_id: str) -> list[m.CostRoutingRule]:
    return list(
        db.scalars(
            select(m.CostRoutingRule)
            .where(m.CostRoutingRule.company_id == company_id)
            .order_by(m.CostRoutingRule.task_type)
        ).all()
    )


def rule_for(db: Session, company_id: str, task_type: str) -> m.CostRoutingRule | None:
    return db.scalar(
        select(m.CostRoutingRule).where(
            m.CostRoutingRule.company_id == company_id,
            m.CostRoutingRule.task_type == task_type,
        )
    )


def create_decision(db: Session, row: m.CostRoutingDecision) -> None:
    db.add(row)


def quota_for(
    db: Session, company_id: str, user_id: str, period_start: datetime
) -> m.EmployeeMonthQuota | None:
    return db.scalar(
        select(m.EmployeeMonthQuota).where(
            m.EmployeeMonthQuota.company_id == company_id,
            m.EmployeeMonthQuota.user_id == user_id,
            m.EmployeeMonthQuota.period_start == period_start,
        )
    )


def quotas(db: Session, company_id: str, user_id: str | None = None) -> list[m.EmployeeMonthQuota]:
    statement = select(m.EmployeeMonthQuota).where(m.EmployeeMonthQuota.company_id == company_id)
    if user_id:
        statement = statement.where(m.EmployeeMonthQuota.user_id == user_id)
    return list(
        db.scalars(statement.order_by(m.EmployeeMonthQuota.period_start.desc(), m.EmployeeMonthQuota.user_id)).all()
    )


def reservation_by_run(
    db: Session, company_id: str, run_kind: str, platform_run_id: str
) -> m.CostReservation | None:
    return db.scalar(
        select(m.CostReservation).where(
            m.CostReservation.company_id == company_id,
            m.CostReservation.run_kind == run_kind,
            m.CostReservation.platform_run_id == platform_run_id,
        )
    )


def reservation_by_id(db: Session, company_id: str, reservation_id: str) -> m.CostReservation | None:
    return db.scalar(
        select(m.CostReservation).where(
            m.CostReservation.company_id == company_id,
            m.CostReservation.id == reservation_id,
        )
    )


def reservations(
    db: Session, company_id: str, user_id: str | None = None
) -> list[m.CostReservation]:
    statement = select(m.CostReservation).where(m.CostReservation.company_id == company_id)
    if user_id:
        statement = statement.where(m.CostReservation.user_id == user_id)
    return list(db.scalars(statement.order_by(m.CostReservation.created_at, m.CostReservation.id)).all())


def audit_events(
    db: Session,
    company_id: str,
    *,
    action: str | None,
    actor: str | None,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[m.CostAuditLog]:
    statement = select(m.CostAuditLog).where(m.CostAuditLog.company_id == company_id)
    if action:
        statement = statement.where(m.CostAuditLog.action == action)
    if actor:
        statement = statement.where(m.CostAuditLog.actor_user_id == actor)
    if start is not None:
        statement = statement.where(m.CostAuditLog.created_at >= start)
    if end is not None:
        statement = statement.where(m.CostAuditLog.created_at <= end)
    return list(db.scalars(statement.order_by(m.CostAuditLog.created_at.desc(), m.CostAuditLog.id).limit(limit)).all())


def usage_details(
    db: Session,
    company_id: str,
    *,
    user_id: str | None,
    project_id: str | None,
    agent_id: str | None,
    model: str | None,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[m.CostUsageDetail]:
    statement = select(m.CostUsageDetail).where(m.CostUsageDetail.company_id == company_id)
    if user_id:
        statement = statement.where(m.CostUsageDetail.user_id == user_id)
    if project_id:
        statement = statement.where(m.CostUsageDetail.project_id == project_id)
    if agent_id:
        statement = statement.where(m.CostUsageDetail.agent_id == agent_id)
    if model:
        statement = statement.where(m.CostUsageDetail.reported_model == model)
    if start is not None:
        statement = statement.where(m.CostUsageDetail.created_at >= start)
    if end is not None:
        statement = statement.where(m.CostUsageDetail.created_at <= end)
    return list(db.scalars(statement.order_by(m.CostUsageDetail.created_at.desc(), m.CostUsageDetail.id).limit(limit)).all())


def usage_details_for_run(
    db: Session, company_id: str, run_id: str
) -> list[m.CostUsageDetail]:
    return list(
        db.scalars(
            select(m.CostUsageDetail).where(
                m.CostUsageDetail.company_id == company_id,
                m.CostUsageDetail.run_id == run_id,
            )
        ).all()
    )


def add_audit(db: Session, row: m.CostAuditLog) -> None:
    db.add(row)


def decimal_value(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None
