"""Run admission: check text, route a model and reserve quota before Runtime.

The service never starts a model run itself. It only produces a route snapshot
and a reservation that the caller must pass to the Runtime after all other
preconditions have been satisfied.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select

from ..auth.errors import AuthError
from ..authz.guard import Principal
from ..core.config import settings
from ..cost import models as cost_models
from ..cost import storage as cost_store
from ..cost.errors import CostError
from ..cost.service import CostService
from ..cost.sensitive import check_submitted_text
from ..cost.usage_math import summarize_tokens
from ..db import session as db_session
from ..db.models import Organization, User
from .contracts import (
    AdmissionBlocked,
    AdmissionDecision,
    AdmissionRequest,
)

logger = logging.getLogger("superagent.admission")

_BLOCKED_REASONS = {
    "SENSITIVE_INPUT": "sensitive_input",
    "SENSITIVE_RUNTIME_INPUT": "sensitive_input",
    "NO_CANDIDATE": "no_candidate",
    "QUOTA_EXCEEDED": "quota_exceeded",
    "RESERVATION_CONFLICT": "reservation_conflict",
    "FORBIDDEN": "forbidden",
    "AUTH_REQUIRED": "auth_required",
    "SESSION_REBIND_REQUIRED": "session_rebind_required",
}

# Failures that are known to have happened before any model call.
_NO_MODEL_CALL_ERRORS = frozenset({"submit_failed", "admission_blocked"})


def _blocked(exc: CostError) -> AdmissionBlocked:
    return AdmissionBlocked(
        exc.code,
        exc.message,
        status_code=exc.status_code,
        blocked_reason=_BLOCKED_REASONS.get(exc.code, exc.code.lower()),
        data=dict(exc.data or {}),
    )


class AdmissionService:
    """One synchronous gate shared by Chat and Inbox background runs."""

    def __init__(self, cost_service: CostService | None = None) -> None:
        self._cost_service = cost_service

    @property
    def cost_service(self) -> CostService:
        if self._cost_service is None:
            self._cost_service = CostService()
        return self._cost_service

    @staticmethod
    def enabled() -> bool:
        return bool(getattr(settings, "cost_admission_enabled", False))

    def check_text(self, text: str | Iterable[str | None] | None) -> None:
        """Reject controlled input before persistence; this never touches the DB."""
        texts: list[str | None]
        if isinstance(text, str) or text is None:
            texts = [text]
        else:
            texts = list(text)
        try:
            check_submitted_text(texts)
        except CostError as exc:
            raise _blocked(exc) from None

    def principal_for(self, identity_id: str, user_id: str | None = None) -> Principal:
        """Build a company-scoped principal from server-held identity data.

        `identity_id` comes from the active request context or server config;
        `user_id`, when present, comes from a server-owned owner field. Neither
        is read from a client request body.
        """
        if not identity_id:
            raise AdmissionBlocked(
                "AUTH_REQUIRED", "业务身份未绑定，运行未启动", status_code=401
            )
        company_id = identity_id
        owner = user_id or identity_id
        role = "member"
        factory = getattr(self.cost_service, "_sessions", None) or db_session.SessionLocal
        try:
            with factory() as db:
                org = db.scalar(
                    select(Organization).where(Organization.identity_id == identity_id)
                )
                if org is not None:
                    company_id = org.id
                    if user_id:
                        user = db.get(User, user_id)
                        if user is None or (
                            user.company_id and user.company_id != company_id
                        ):
                            raise AdmissionBlocked(
                                "FORBIDDEN", "运行归属与当前组织不一致", status_code=403
                            )
                        owner = user.id
                        role = (
                            "admin"
                            if user.company_role in {"admin"}
                            or (user.company_role != "member" and bool(user.is_admin))
                            else "member"
                        )
        except AdmissionBlocked:
            raise
        except Exception as exc:  # noqa: BLE001 - identity lookup must not start a run
            logger.warning(
                "admission principal lookup failed",
                extra={"error_type": type(exc).__name__, "error_category": "auth_required"},
            )
            raise AdmissionBlocked(
                "AUTH_REQUIRED", "无法确认运行归属，运行未启动", status_code=401
            ) from None
        return Principal(company_id=company_id, user_id=owner, company_role=role)

    def _existing_reservation(
        self, principal: Principal, request: AdmissionRequest
    ) -> cost_models.CostReservation | None:
        factory = getattr(self.cost_service, "_sessions", None) or db_session.SessionLocal
        with factory() as db:
            return cost_store.reservation_by_run(
                db,
                principal.company_id,
                request.run_kind.value,
                request.platform_run_id,
            )

    def _decision_snapshot(
        self, company_id: str, run_id: str
    ) -> dict[str, Any] | None:
        """Reuse the first route decision; a run may only be routed once."""
        factory = getattr(self.cost_service, "_sessions", None) or db_session.SessionLocal
        with factory() as db:
            row = db.scalar(
                select(cost_models.CostRoutingDecision).where(
                    cost_models.CostRoutingDecision.company_id == company_id,
                    cost_models.CostRoutingDecision.run_id == run_id,
                )
            )
            if row is None:
                return None
            return {
                "decision_id": row.id,
                "run_id": row.run_id,
                "task_type": row.task_type,
                "selected_cli": row.selected_cli,
                "selected_model": row.selected_model,
                "tier": row.tier,
                "source": row.source,
                "reason_code": row.reason_code,
                "excluded": list(row.excluded or []),
                "rule_version": row.rule_version,
            }

    def admit(self, request: AdmissionRequest) -> AdmissionDecision:
        """Check, route and reserve one run. On failure raise AdmissionBlocked only."""
        self.check_text(request.text)
        if not self.enabled():
            logger.debug(
                "admission_disabled",
                extra={"run_kind": request.run_kind.value, "run_id": request.platform_run_id},
            )
            return AdmissionDecision(disabled=True)

        principal = request.principal
        if not getattr(principal, "company_id", None) or not getattr(principal, "user_id", None):
            raise AdmissionBlocked(
                "AUTH_REQUIRED", "业务身份未绑定，运行未启动", status_code=401
            )
        idem = request.request_id or request.platform_run_id
        try:
            existing = self._existing_reservation(principal, request)
            if existing is not None:
                # The reservation is the idempotency anchor. Reusing it must not
                # insert a second route decision for the same platform run.
                route = self._decision_snapshot(
                    principal.company_id, request.platform_run_id
                )
                reserved = self.cost_service.reserve(
                    principal,
                    run_kind=request.run_kind.value,
                    platform_run_id=request.platform_run_id,
                    amount=request.amount,
                    request_id=idem,
                )
                if route is None:
                    route = self.cost_service.route(
                        principal,
                        task_type=request.task_type or request.run_kind.value,
                        run_id=request.platform_run_id,
                        requested_model=request.requested_model,
                        session_binding=request.session_binding,
                        data_scope=request.data_scope,
                        request_id=idem,
                    )
            else:
                route = self.cost_service.route(
                    principal,
                    task_type=request.task_type or request.run_kind.value,
                    run_id=request.platform_run_id,
                    requested_model=request.requested_model,
                    session_binding=request.session_binding,
                    data_scope=request.data_scope,
                    request_id=idem,
                )
                reserved = self.cost_service.reserve(
                    principal,
                    run_kind=request.run_kind.value,
                    platform_run_id=request.platform_run_id,
                    amount=request.amount,
                    request_id=idem,
                )
        except CostError as exc:
            raise _blocked(exc) from None
        except AuthError as exc:
            raise AdmissionBlocked(
                "AUTH_REQUIRED", exc.message, status_code=exc.status_code
            ) from None
        except Exception as exc:  # noqa: BLE001 - never let a raw error start a run
            logger.warning(
                "admission failed",
                extra={
                    "run_kind": request.run_kind.value,
                    "run_id": request.platform_run_id,
                    "error_type": type(exc).__name__,
                    "error_category": "admission_blocked",
                },
            )
            raise AdmissionBlocked(
                "ADMISSION_FAILED", "准入检查失败，运行未启动", status_code=500
            ) from None
        reservation = reserved.get("reservation") if isinstance(reserved, dict) else None
        return AdmissionDecision(route=route, reservation=reservation)

    @staticmethod
    def settlement_payload(
        usage: Any,
        *,
        status: str,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        """Choose a final reconcile action without treating unknown as zero."""
        reported = bool(getattr(usage, "reported", False))
        values = summarize_tokens(
            [getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None)]
        )
        if reported and values["complete"]:
            return {
                "action": "settle",
                "reason": "runtime_usage_reported",
                "settled_tokens": values["known_total"],
            }
        if status == "failed" and error_code in _NO_MODEL_CALL_ERRORS:
            return {"action": "release", "reason": "no_model_call_confirmed"}
        return {"action": "unknown", "reason": "usage_reported_incompletely"}

    def finalize(
        self,
        principal: Principal,
        reservation_id: str,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Forward one terminal reservation action to CostService.reconcile.

        Terminal reconciliation is an internal bookkeeping action, not a user
        admin command: the caller keeps the original company/user attribution
        while the service supplies the authority needed to close its own run.
        """
        internal_principal = Principal(
            company_id=principal.company_id,
            user_id=principal.user_id,
            company_role="admin",
        )
        try:
            return self.cost_service.reconcile(
                internal_principal,
                reservation_id,
                payload,
                request_id=request_id or reservation_id,
            )
        except CostError as exc:
            raise _blocked(exc) from None
        except AuthError as exc:
            raise AdmissionBlocked(
                "AUTH_REQUIRED", exc.message, status_code=exc.status_code
            ) from None

    def finalize_decision(
        self,
        decision: AdmissionDecision | None,
        principal: Principal | None,
        usage: Any,
        *,
        status: str,
        error_code: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Finalize a reservation once; a missing decision is a no-op."""
        if decision is None or decision.reservation is None or principal is None:
            return None
        reservation = decision.reservation
        reservation_id = reservation.get("reservation_id") or reservation.get("id")
        if not reservation_id:
            return None
        payload = self.settlement_payload(usage, status=status, error_code=error_code)
        return self.finalize(
            principal,
            str(reservation_id),
            payload,
            request_id=request_id or str(reservation_id),
        )


__all__ = ["AdmissionService"]
