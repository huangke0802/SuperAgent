"""Cost governance service: routing, quotas, usage and redacted audit.

Pure arithmetic and redaction live in the sibling modules; this file owns
transactions, identity scope and the durable state machine. It never starts a
model run and never performs a paid probe.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth.errors import AuthError
from ..authz.guard import COMPANY_ADMIN, ResourceRef, authorize
from ..chat.usage import aggregate_usage
from ..db import session as db_session
from ..db.ids import new_id
from ..db.models import ChatUsage, CliEngine, CliInstallation, TaskUsage
from ..runtime.contracts import Usage
from . import models as m
from . import storage as store
from .errors import CostError
from .pricing import CostEstimate, PriceSnapshot, estimate_cost, summarize_estimates
from .quota_math import can_reserve, deduction_after_settlement, period_for
from .redaction import safe_detail
from .routing_math import TIER_ORDER, Candidate, RoutingRule, choose_candidate
from .sensitive import check_submitted_text
from .usage_math import summarize_tokens

RUN_KINDS = frozenset({"chat", "task", "inbox_analysis", "inbox_advancement"})
RESERVATION_STATES = frozenset({"reserved", "unknown", "settled", "released", "conflict"})
PAGE_DEFAULT = 50
PAGE_MAX = 100


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    aware = _aware(value)
    return aware.isoformat() if aware is not None else None


def _money(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return str(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _integer(value: Any, *, field: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        raise CostError(422, "VALIDATION_ERROR", f"{field} 必须是整数")
    try:
        number = int(value)
    except (ValueError, TypeError):
        raise CostError(422, "VALIDATION_ERROR", f"{field} 必须是整数") from None
    if number < minimum:
        raise CostError(422, "VALIDATION_ERROR", f"{field} 不能小于 {minimum}")
    return number


def _decimal(value: Any, *, field: str, allow_none: bool = False) -> Decimal | None:
    if value is None:
        if allow_none:
            return None
        raise CostError(422, "VALIDATION_ERROR", f"{field} 必须是十进制数值")
    if isinstance(value, bool):
        raise CostError(422, "VALIDATION_ERROR", f"{field} 必须是十进制数值")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise CostError(422, "VALIDATION_ERROR", f"{field} 必须是十进制数值") from None
    if number < 0:
        raise CostError(422, "VALIDATION_ERROR", f"{field} 不能为负数")
    return number


def _parse_time(value: Any, *, field: str) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _aware(value)
    if not isinstance(value, str):
        raise CostError(422, "VALIDATION_ERROR", f"{field} 时间格式不正确")
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise CostError(422, "VALIDATION_ERROR", f"{field} 时间格式不正确") from None
    return _aware(parsed)


def _fail(status: int, code: str, message: str, data: dict[str, Any] | None = None) -> None:
    raise CostError(status, code, message, data)


def _not_found(kind: str) -> None:
    _fail(404, "NOT_FOUND", f"{kind}不存在或无权访问")


def _texts(value: Any) -> list[str]:
    found: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, str):
            found.append(item)
        elif isinstance(item, dict):
            for child in item.values():
                walk(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                walk(child)

    walk(value)
    return found


class CostService:
    """Scoped cost governance operations. All methods are synchronous."""

    def __init__(
        self,
        session_factory: Callable[[], Session] | None = None,
        *,
        timezone_name: str = "UTC",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_factory or db_session.SessionLocal
        self.timezone_name = timezone_name
        self._clock = clock or _now

    def now(self) -> datetime:
        return _aware(self._clock()) or _now()

    def _session(self) -> Session:
        return self._sessions()

    @staticmethod
    def _require_admin(principal: Any) -> None:
        try:
            authorize(
                principal=principal,
                resource=ResourceRef("cost", "company", company_id=principal.company_id),
                action="manage",
                roles=[COMPANY_ADMIN] if principal.is_company_admin else ["member"],
                allowed_roles=[COMPANY_ADMIN],
            )
        except AuthError as exc:
            if exc.status_code == 404:
                _not_found("资源")
            if exc.status_code == 401:
                _fail(401, "AUTH_REQUIRED", exc.message)
            _fail(403, "FORBIDDEN", "当前账号无权管理成本配置")

    @staticmethod
    def _check_text(payload: Any) -> None:
        check_submitted_text(_texts(payload))

    def _audit(
        self,
        db: Session,
        principal: Any,
        *,
        action: str,
        object_type: str,
        object_id: str,
        detail: Any,
        request_id: str | None,
        result: str = "success",
    ) -> None:
        store.add_audit(
            db,
            m.CostAuditLog(
                id=new_id(),
                company_id=principal.company_id,
                actor_user_id=principal.user_id,
                actor_kind="user",
                action=action,
                object_type=object_type,
                object_id=object_id,
                result=result,
                detail=safe_detail(detail),
                request_id=request_id,
                created_at=self.now(),
            ),
        )

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------
    @staticmethod
    def candidate_json(row: m.CostModelCandidate) -> dict[str, Any]:
        actions = ["enable", "disable", "update"] if row.enabled else ["enable", "update"]
        return {
            "id": row.id,
            "candidate_id": row.id,
            "company_id": row.company_id,
            "cli_id": row.cli_id,
            "model_id": row.model_id,
            "description": row.description,
            "enabled": bool(row.enabled),
            "tier": row.tier,
            "task_types": list(row.task_types or []),
            "rank": row.rank,
            "priority": row.rank,
            "supports_model_selection": bool(row.supports_model_selection),
            "supports_model_pin": bool(row.supports_model_selection),
            "data_scope": row.data_scope,
            "compatibility": row.compatibility or {},
            "actions": actions,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    @staticmethod
    def price_json(row: m.CostPriceVersion) -> dict[str, Any]:
        cache_price = row.cache_read_price if row.cache_read_price is not None else row.cache_write_price
        return {
            "id": row.id,
            "price_id": row.id,
            "company_id": row.company_id,
            "candidate_id": row.candidate_id,
            "version": row.version,
            "currency": row.currency,
            "unit": row.unit,
            "input_price": _number(row.input_price),
            "output_price": _number(row.output_price),
            "cache_price": _number(cache_price),
            "cache_read_price": _money(row.cache_read_price),
            "cache_write_price": _money(row.cache_write_price),
            "cache_read_in_input": row.cache_read_in_input,
            "cache_write_in_input": row.cache_write_in_input,
            "reasoning_in_output": row.reasoning_in_output,
            "field_version": row.field_version,
            "source": row.source,
            "effective_at": _iso(row.effective_at),
            "created_at": _iso(row.created_at),
        }

    @staticmethod
    def rule_json(row: m.CostRoutingRule) -> dict[str, Any]:
        return {
            "id": row.id,
            "company_id": row.company_id,
            "task_type": row.task_type,
            "default_tier": row.default_tier,
            "allowed_tiers": list(row.allowed_tiers or []),
            "default_chat_candidate_id": row.default_chat_candidate_id,
            "allow_user_selection": bool(row.allow_user_selection),
            "candidate_ids": list(row.candidate_ids or []),
            "strategy": row.strategy,
            "enabled": bool(row.enabled),
            "rule_version": row.rule_version,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    @staticmethod
    def quota_json(row: m.EmployeeMonthQuota | dict[str, Any]) -> dict[str, Any]:
        if isinstance(row, dict):
            return dict(row)
        return {
            "id": row.id,
            "company_id": row.company_id,
            "user_id": row.user_id,
            "period_start": _iso(row.period_start),
            "period_end": _iso(row.period_end),
            "timezone_name": row.timezone_name,
            "timezone": row.timezone_name,
            "monthly_limit": row.monthly_limit,
            "unlimited": bool(row.unlimited),
            "configured": bool(row.configured),
            "settled_tokens": row.settled_tokens,
            "reserved_tokens": row.reserved_tokens,
            "overage": bool(
                not row.unlimited
                and row.monthly_limit is not None
                and row.settled_tokens + row.reserved_tokens > row.monthly_limit
            ),
            "unsettled_count": row.unsettled_count,
            "version": row.version,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    @staticmethod
    def reservation_json(row: m.CostReservation, *, reused: bool = False) -> dict[str, Any]:
        terminal = row.status in {"settled", "released", "unknown", "conflict"}
        actions = [] if terminal else ["settle", "release", "unknown", "conflict"]
        return {
            "id": row.id,
            "reservation_id": row.id,
            "company_id": row.company_id,
            "user_id": row.user_id,
            "run_kind": row.run_kind,
            "platform_run_id": row.platform_run_id,
            "period_start": _iso(row.period_start),
            "amount": row.amount,
            "reserved_tokens": row.amount,
            "status": row.status,
            "final_tokens": row.final_tokens,
            "settled_tokens": row.final_tokens,
            "over_budget": bool(row.over_budget),
            "version": row.version,
            "request_id": row.request_id,
            "source": row.source,
            "reason": row.reason or None,
            "actions": actions,
            "terminal_at": _iso(row.terminal_at),
            "reused": reused,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    @staticmethod
    def audit_json(row: m.CostAuditLog) -> dict[str, Any]:
        return {
            "id": row.id,
            "event_id": row.id,
            "company_id": row.company_id,
            "actor": row.actor_user_id,
            "actor_user_id": row.actor_user_id,
            "actor_kind": row.actor_kind,
            "action": row.action,
            "object_type": row.object_type,
            "object_id": row.object_id,
            "result": row.result,
            "detail": row.detail,
            "request_id": row.request_id,
            "created_at": _iso(row.created_at),
        }

    # ------------------------------------------------------------------
    # Candidates and compatibility
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_tier(tier: Any) -> str:
        if tier not in TIER_ORDER:
            _fail(422, "VALIDATION_ERROR", "能力档位必须是 economy、standard 或 high")
        return str(tier)

    @staticmethod
    def _validate_task_types(values: Any) -> list[str]:
        if values is None:
            return []
        if not isinstance(values, list) or any(not isinstance(item, str) or not item for item in values):
            _fail(422, "VALIDATION_ERROR", "task_types 必须是非空字符串数组")
        return list(dict.fromkeys(values))

    @staticmethod
    def _engine(db: Session, cli_id: str) -> CliEngine:
        engine = db.scalar(select(CliEngine).where(CliEngine.key == cli_id))
        if engine is None or not engine.active:
            _fail(422, "NO_CANDIDATE", "CLI 适配器未注册或已停用")
        return engine

    @staticmethod
    def _local_check(db: Session, cli_id: str) -> CliInstallation:
        installation = db.scalar(
            select(CliInstallation).where(CliInstallation.cli_key == cli_id)
        )
        if installation is None or not installation.installed:
            _fail(422, "NO_CANDIDATE", "CLI 本地配置检查未通过，未发起付费探测")
        return installation

    def list_candidates(self, principal: Any) -> dict[str, Any]:
        self._require_admin(principal)
        with self._session() as db:
            return {"candidates": [self.candidate_json(row) for row in store.candidates(db, principal.company_id)]}

    def create_candidate(
        self, principal: Any, payload: dict[str, Any], *, request_id: str | None = None
    ) -> dict[str, Any]:
        self._require_admin(principal)
        self._check_text(payload)
        cli_id = str(payload.get("cli_id") or "").strip()
        model_id = str(payload.get("model_id") or "").strip()
        if not cli_id or not model_id:
            _fail(422, "VALIDATION_ERROR", "cli_id 与 model_id 不能为空")
        tier = self._validate_tier(payload.get("tier", "standard"))
        task_types = self._validate_task_types(payload.get("task_types"))
        rank_value = payload.get("priority", payload.get("rank", 0))
        rank = _integer(rank_value, field="priority", minimum=-1000)
        enabled = bool(payload.get("enabled", False))
        description = str(payload.get("description") or "")
        supports_selection = bool(
            payload.get("supports_model_pin", payload.get("supports_model_selection", True))
        )
        data_scope = str(payload.get("data_scope") or "company")
        compatibility = payload.get("compatibility")
        now = self.now()
        with self._session() as db:
            try:
                with db.begin():
                    self._engine(db, cli_id)
                    if enabled:
                        self._local_check(db, cli_id)
                    if store.candidate_by_model(db, principal.company_id, cli_id, model_id):
                        _fail(409, "CANDIDATE_EXISTS", "该公司已配置相同的 CLI 与模型")
                    row = m.CostModelCandidate(
                        id=new_id(),
                        company_id=principal.company_id,
                        cli_id=cli_id,
                        model_id=model_id,
                        description=description,
                        enabled=enabled,
                        tier=tier,
                        task_types=task_types,
                        rank=rank,
                        supports_model_selection=supports_selection,
                        data_scope=data_scope,
                        compatibility=compatibility if isinstance(compatibility, dict) else None,
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(row)
                    self._audit(
                        db,
                        principal,
                        action="cost_candidate_create",
                        object_type="candidate",
                        object_id=row.id,
                        detail={"cli_id": cli_id, "model_id": model_id, "description": description},
                        request_id=request_id,
                    )
                return {"candidate": self.candidate_json(row)}
            except IntegrityError:
                _fail(409, "CANDIDATE_EXISTS", "该公司已配置相同的 CLI 与模型")

    def update_candidate(
        self,
        principal: Any,
        candidate_id: str,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_admin(principal)
        self._check_text(payload)
        with self._session() as db:
            with db.begin():
                row = store.candidate_by_id(db, principal.company_id, candidate_id)
                if row is None:
                    _not_found("模型候选")
                if "tier" in payload:
                    row.tier = self._validate_tier(payload["tier"])
                if "task_types" in payload:
                    row.task_types = self._validate_task_types(payload["task_types"])
                if "rank" in payload or "priority" in payload:
                    row.rank = _integer(
                        payload.get("priority", payload.get("rank")), field="priority", minimum=-1000
                    )
                if "description" in payload:
                    row.description = str(payload["description"] or "")
                if "supports_model_selection" in payload or "supports_model_pin" in payload:
                    row.supports_model_selection = bool(
                        payload.get("supports_model_pin", payload.get("supports_model_selection"))
                    )
                if "data_scope" in payload:
                    row.data_scope = str(payload["data_scope"] or "company")
                if "compatibility" in payload:
                    value = payload["compatibility"]
                    row.compatibility = value if isinstance(value, dict) else None
                if "enabled" in payload:
                    enabled = bool(payload["enabled"])
                    if enabled:
                        self._local_check(db, row.cli_id)
                    row.enabled = enabled
                row.updated_at = self.now()
                self._audit(
                    db,
                    principal,
                    action="cost_candidate_update",
                    object_type="candidate",
                    object_id=row.id,
                    detail={"fields": sorted(payload.keys()), "description": row.description},
                    request_id=request_id,
                )
            return {"candidate": self.candidate_json(row)}

    def set_candidate_enabled(
        self,
        principal: Any,
        candidate_id: str,
        enabled: bool,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_admin(principal)
        with self._session() as db:
            with db.begin():
                row = store.candidate_by_id(db, principal.company_id, candidate_id)
                if row is None:
                    _not_found("模型候选")
                if enabled:
                    # Local configuration only. No paid model probe is performed.
                    self._local_check(db, row.cli_id)
                row.enabled = enabled
                row.updated_at = self.now()
                self._audit(
                    db,
                    principal,
                    action="cost_candidate_enable" if enabled else "cost_candidate_disable",
                    object_type="candidate",
                    object_id=row.id,
                    detail={"cli_id": row.cli_id, "model_id": row.model_id},
                    request_id=request_id,
                )
            return {"candidate": self.candidate_json(row)}

    # ------------------------------------------------------------------
    # Immutable price versions
    # ------------------------------------------------------------------
    def list_prices(self, principal: Any, candidate_id: str | None = None) -> dict[str, Any]:
        self._require_admin(principal)
        with self._session() as db:
            return {
                "prices": [
                    self.price_json(row)
                    for row in store.prices(db, principal.company_id, candidate_id)
                ]
            }

    def create_price(
        self, principal: Any, payload: dict[str, Any], *, request_id: str | None = None
    ) -> dict[str, Any]:
        self._require_admin(principal)
        self._check_text(payload)
        candidate_id = str(payload.get("candidate_id") or "")
        currency = str(payload.get("currency") or "").strip().upper()
        unit = str(payload.get("unit") or "token")
        if not currency or unit != "token":
            _fail(422, "VALIDATION_ERROR", "价格需要币种与 token 计量单位")
        input_price = _decimal(payload.get("input_price"), field="input_price", allow_none=True)
        output_price = _decimal(payload.get("output_price"), field="output_price", allow_none=True)
        cache_value = payload.get("cache_read_price", payload.get("cache_price"))
        cache_price = _decimal(cache_value, field="cache_price", allow_none=True)
        read_price = _decimal(payload.get("cache_read_price"), field="cache_read_price", allow_none=True) or cache_price
        write_price = _decimal(payload.get("cache_write_price"), field="cache_write_price", allow_none=True)
        effective = _parse_time(payload.get("effective_at"), field="effective_at") or self.now()
        source = str(payload.get("source") or "")
        field_version = str(payload.get("field_version") or "unknown")
        with self._session() as db:
            try:
                with db.begin():
                    candidate = store.candidate_by_id(db, principal.company_id, candidate_id)
                    if candidate is None:
                        _not_found("模型候选")
                    history = store.prices(db, principal.company_id, candidate_id)
                    version = max((row.version for row in history), default=0) + 1
                    row = m.CostPriceVersion(
                        id=new_id(),
                        company_id=principal.company_id,
                        candidate_id=candidate_id,
                        version=version,
                        currency=currency,
                        unit=unit,
                        input_price=input_price,
                        output_price=output_price,
                        cache_read_price=read_price,
                        cache_write_price=write_price,
                        cache_read_in_input=payload.get("cache_read_in_input"),
                        cache_write_in_input=payload.get("cache_write_in_input"),
                        reasoning_in_output=payload.get("reasoning_in_output"),
                        field_version=field_version,
                        source=source,
                        effective_at=effective,
                        created_at=self.now(),
                    )
                    db.add(row)
                    self._audit(
                        db,
                        principal,
                        action="cost_price_create",
                        object_type="price",
                        object_id=row.id,
                        detail={"candidate_id": candidate_id, "version": version, "source": source},
                        request_id=request_id,
                    )
                return {"price": self.price_json(row)}
            except IntegrityError:
                _fail(409, "RESERVATION_CONFLICT", "价格版本已存在，历史版本不可覆盖")

    # ------------------------------------------------------------------
    # Routing rules and decisions
    # ------------------------------------------------------------------
    @staticmethod
    def _next_rule_version(current: str | None) -> str:
        try:
            number = int(str(current or "rule-0").rsplit("-", 1)[-1]) + 1
        except ValueError:
            number = 2
        return f"rule-{number}"

    def list_rules(self, principal: Any) -> dict[str, Any]:
        self._require_admin(principal)
        with self._session() as db:
            return {"rules": [self.rule_json(row) for row in store.rules(db, principal.company_id)]}

    def update_rule(
        self,
        principal: Any,
        task_type: str,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_admin(principal)
        self._check_text(payload)
        if not task_type:
            _fail(422, "VALIDATION_ERROR", "task_type 不能为空")
        allowed = payload.get("allowed_tiers")
        if allowed is not None:
            if not isinstance(allowed, list) or not allowed:
                _fail(422, "VALIDATION_ERROR", "allowed_tiers 不能为空")
            if any(item not in TIER_ORDER for item in allowed):
                _fail(422, "VALIDATION_ERROR", "allowed_tiers 包含未知档位")
            allowed_tiers = list(dict.fromkeys(allowed))
        else:
            allowed_tiers = []
        default_tier = payload.get("default_tier")
        if default_tier is not None and default_tier not in TIER_ORDER:
            _fail(422, "VALIDATION_ERROR", "default_tier 未知")
        candidate_ids = payload.get("candidate_ids")
        if candidate_ids is not None and (
            not isinstance(candidate_ids, list)
            or any(not isinstance(item, str) for item in candidate_ids)
        ):
            _fail(422, "VALIDATION_ERROR", "candidate_ids 必须是字符串数组")
        strategy = str(payload.get("strategy") or default_tier or "standard")
        enabled = bool(payload.get("enabled", True))
        with self._session() as db:
            with db.begin():
                row = store.rule_for(db, principal.company_id, task_type)
                if row is None:
                    now = self.now()
                    resolved_default = default_tier or "standard"
                    resolved_allowed = allowed_tiers or [resolved_default, "high"]
                    if resolved_default not in resolved_allowed:
                        resolved_allowed.append(resolved_default)
                    row = m.CostRoutingRule(
                        id=new_id(),
                        company_id=principal.company_id,
                        task_type=task_type,
                        default_tier=resolved_default,
                        allowed_tiers=resolved_allowed,
                        default_chat_candidate_id=payload.get("default_chat_candidate_id"),
                        allow_user_selection=bool(payload.get("allow_user_selection", True)),
                        candidate_ids=list(candidate_ids or []),
                        strategy=strategy,
                        enabled=enabled,
                        rule_version=self._next_rule_version(None),
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(row)
                else:
                    next_default = default_tier or row.default_tier
                    next_allowed = allowed_tiers or list(row.allowed_tiers or [])
                    if next_default not in next_allowed:
                        next_allowed.append(next_default)
                    row.default_tier = next_default
                    row.allowed_tiers = next_allowed
                    if "default_chat_candidate_id" in payload:
                        row.default_chat_candidate_id = payload.get("default_chat_candidate_id")
                    if "allow_user_selection" in payload:
                        row.allow_user_selection = bool(payload["allow_user_selection"])
                    if "candidate_ids" in payload:
                        row.candidate_ids = list(candidate_ids or [])
                    if "strategy" in payload:
                        row.strategy = strategy
                    if "enabled" in payload:
                        row.enabled = enabled
                    row.rule_version = self._next_rule_version(row.rule_version)
                    row.updated_at = self.now()
                self._audit(
                    db,
                    principal,
                    action="cost_rule_update",
                    object_type="rule",
                    object_id=row.id,
                    detail={"task_type": task_type, "rule_version": row.rule_version},
                    request_id=request_id,
                )
            return {"rule": self.rule_json(row)}

    def route(
        self,
        principal: Any,
        *,
        task_type: str,
        run_id: str | None = None,
        requested_model: str | None = None,
        session_binding: str | None = None,
        data_scope: str = "company",
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if not task_type:
            _fail(422, "VALIDATION_ERROR", "task_type 不能为空")
        decided_run_id = run_id or new_id()
        with self._session() as db:
            with db.begin():
                rule_row = store.rule_for(db, principal.company_id, task_type)
                default_rule = rule_row is not None
                rule = (
                    RoutingRule(
                        task_type=task_type,
                        default_tier=rule_row.default_tier,
                        allowed_tiers=frozenset(rule_row.allowed_tiers or []),
                        default_chat_candidate_id=rule_row.default_chat_candidate_id,
                        allow_user_selection=bool(rule_row.allow_user_selection),
                        rule_version=rule_row.rule_version,
                    )
                    if rule_row is not None
                    else RoutingRule(
                        task_type=task_type,
                        default_tier="standard",
                        allowed_tiers=frozenset({"standard", "high"}),
                        allow_user_selection=True,
                        rule_version="default-1",
                    )
                )
                excluded: list[str] = []
                candidates: list[Candidate] = []
                for row in store.candidates(db, principal.company_id):
                    installation = db.scalar(
                        select(CliInstallation).where(CliInstallation.cli_key == row.cli_id)
                    )
                    capability_ok = installation is not None and bool(installation.installed)
                    if requested_model and not row.supports_model_selection:
                        excluded.append(f"{row.id}:candidate_model_selection_unsupported")
                        continue
                    candidates.append(
                        Candidate(
                            id=row.id,
                            cli_key=row.cli_id,
                            model_id=row.model_id,
                            tier=row.tier,
                            rank=row.rank,
                            task_types=frozenset(row.task_types or []),
                            enabled=bool(row.enabled),
                            permission_ok=True,
                            capability_ok=capability_ok,
                            data_scopes=frozenset({row.data_scope}),
                        )
                    )
                requested_id = requested_model
                if requested_model:
                    matched = [
                        item.id for item in candidates if item.model_id == requested_model
                    ]
                    if matched:
                        requested_id = matched[0]
                choice = choose_candidate(
                    candidates,
                    rule,
                    task_type=task_type,
                    requested_model=requested_id,
                    session_binding=session_binding,
                    data_scope=data_scope,
                )
                excluded.extend(choice.excluded)
                if choice.reason_code == "MODEL_NOT_ALLOWED":
                    _fail(403, "FORBIDDEN", "用户指定的模型不在允许范围")
                if choice.reason_code == "NO_MODEL_CANDIDATE":
                    _fail(404, "NO_CANDIDATE", "没有符合权限与能力要求的模型候选", {"excluded": excluded})
                if choice.reason_code == "SESSION_REBIND_REQUIRED":
                    _fail(409, "SESSION_REBIND_REQUIRED", "会话绑定的模型已不可用，请新建平台会话")
                selected = choice.selected
                decision = m.CostRoutingDecision(
                    id=new_id(),
                    company_id=principal.company_id,
                    run_id=decided_run_id,
                    task_type=task_type,
                    candidate_snapshot=[item.id for item in candidates],
                    excluded=list(dict.fromkeys(excluded)),
                    selected_cli=selected.cli_key if selected else None,
                    selected_model=selected.model_id if selected else None,
                    tier=selected.tier if selected else None,
                    source=choice.source,
                    reason_code=choice.reason_code,
                    rule_version=choice.rule_version,
                    decided_at=self.now(),
                    created_at=self.now(),
                )
                store.create_decision(db, decision)
                self._audit(
                    db,
                    principal,
                    action="cost_route",
                    object_type="decision",
                    object_id=decision.id,
                    detail={
                        "run_id": decided_run_id,
                        "task_type": task_type,
                        "reason": choice.reason_code,
                        "default_rule": default_rule,
                    },
                    request_id=request_id,
                )
            return {
                "decision_id": decision.id,
                "run_id": decided_run_id,
                "task_type": task_type,
                "selected_cli": decision.selected_cli,
                "selected_model": decision.selected_model,
                "tier": decision.tier,
                "source": decision.source,
                "reason_code": decision.reason_code,
                "excluded": decision.excluded,
                "rule_version": decision.rule_version,
            }

    # ------------------------------------------------------------------
    # Monthly quotas and reservations
    # ------------------------------------------------------------------
    def list_quotas(self, principal: Any) -> dict[str, Any]:
        self._require_admin(principal)
        with self._session() as db:
            return {"quotas": [self.quota_json(row) for row in store.quotas(db, principal.company_id)]}

    def update_quota(
        self,
        principal: Any,
        user_id: str,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_admin(principal)
        self._check_text(payload)
        if not user_id:
            _fail(422, "VALIDATION_ERROR", "user_id 不能为空")
        monthly_value = payload.get("monthly_limit")
        if "unlimited" in payload:
            unlimited = bool(payload["unlimited"])
        else:
            unlimited = monthly_value is None
        if unlimited:
            monthly_limit = None
        elif monthly_value is not None:
            monthly_limit = _integer(monthly_value, field="monthly_limit", minimum=0)
        else:
            _fail(422, "VALIDATION_ERROR", "有限额度必须提供 monthly_limit")
        timezone_name = str(
            payload.get("timezone") or payload.get("timezone_name") or self.timezone_name
        )
        period = period_for(self.now(), timezone_name)
        start = _aware(period.start)
        end = _aware(period.end)
        with self._session() as db:
            with db.begin():
                row = store.quota_for(db, principal.company_id, user_id, start)
                if row is None:
                    now = self.now()
                    row = m.EmployeeMonthQuota(
                        id=new_id(),
                        company_id=principal.company_id,
                        user_id=user_id,
                        period_start=start,
                        period_end=end,
                        timezone_name=period.timezone_name,
                        monthly_limit=monthly_limit,
                        unlimited=unlimited,
                        configured=True,
                        settled_tokens=0,
                        reserved_tokens=0,
                        unsettled_count=0,
                        version=1,
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(row)
                else:
                    row.monthly_limit = monthly_limit
                    row.unlimited = unlimited
                    row.configured = True
                    row.timezone_name = period.timezone_name
                    row.version += 1
                    row.updated_at = self.now()
                self._audit(
                    db,
                    principal,
                    action="cost_quota_update",
                    object_type="quota",
                    object_id=row.id,
                    detail={
                        "user_id": user_id,
                        "unlimited": unlimited,
                        "monthly_limit": monthly_limit,
                        "period_start": period.start.isoformat(),
                    },
                    request_id=request_id,
                )
            return {"quota": self.quota_json(row)}

    def my_quota(self, principal: Any) -> dict[str, Any]:
        period = period_for(self.now(), self.timezone_name)
        start = _aware(period.start)
        with self._session() as db:
            row = store.quota_for(db, principal.company_id, principal.user_id, start)
            if row is not None:
                return {"quota": self.quota_json(row)}
        return {
            "quota": {
                "company_id": principal.company_id,
                "user_id": principal.user_id,
                "period_start": start.isoformat(),
                "period_end": _aware(period.end).isoformat(),
                "timezone_name": period.timezone_name,
                "timezone": period.timezone_name,
                "monthly_limit": None,
                "unlimited": True,
                "configured": False,
                "settled_tokens": 0,
                "reserved_tokens": 0,
                "overage": False,
                "unsettled_count": 0,
                "version": 0,
                "created_at": None,
                "updated_at": None,
            }
        }

    def reserve(
        self,
        principal: Any,
        *,
        run_kind: str,
        platform_run_id: str,
        amount: int,
        user_id: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if run_kind not in RUN_KINDS:
            _fail(422, "VALIDATION_ERROR", "run_kind 不受支持")
        if not platform_run_id:
            _fail(422, "VALIDATION_ERROR", "platform_run_id 不能为空")
        reserve_amount = _integer(amount, field="amount", minimum=1)
        owner = user_id or principal.user_id
        with self._session() as db:
            try:
                with db.begin():
                    existing = store.reservation_by_run(db, principal.company_id, run_kind, platform_run_id)
                    if existing is not None:
                        if existing.amount != reserve_amount or existing.user_id != owner:
                            _fail(409, "RESERVATION_CONFLICT", "同一 Run 的预留参数不一致")
                        return {"reservation": self.reservation_json(existing, reused=True), "reused": True}
                    period = period_for(self.now(), self.timezone_name)
                    start = _aware(period.start)
                    quota = store.quota_for(db, principal.company_id, owner, start)
                    if quota is None:
                        now = self.now()
                        quota = m.EmployeeMonthQuota(
                            id=new_id(),
                            company_id=principal.company_id,
                            user_id=owner,
                            period_start=start,
                            period_end=_aware(period.end),
                            timezone_name=period.timezone_name,
                            monthly_limit=None,
                            unlimited=True,
                            configured=False,
                            settled_tokens=0,
                            reserved_tokens=0,
                            unsettled_count=0,
                            version=1,
                            created_at=now,
                            updated_at=now,
                        )
                        db.add(quota)
                        db.flush()
                    if not can_reserve(
                        monthly_limit=quota.monthly_limit,
                        unlimited=bool(quota.unlimited),
                        settled_tokens=quota.settled_tokens,
                        reserved_tokens=quota.reserved_tokens,
                        amount=reserve_amount,
                    ):
                        _fail(409, "QUOTA_EXCEEDED", "本月额度不足，运行未启动")
                    version = quota.version
                    result = db.execute(
                        update(m.EmployeeMonthQuota)
                        .where(
                            m.EmployeeMonthQuota.id == quota.id,
                            m.EmployeeMonthQuota.version == version,
                        )
                        .values(
                            reserved_tokens=quota.reserved_tokens + reserve_amount,
                            unsettled_count=quota.unsettled_count + 1,
                            version=version + 1,
                            updated_at=self.now(),
                        )
                    )
                    if result.rowcount != 1:
                        _fail(409, "RESERVATION_CONFLICT", "额度行版本冲突，请重试")
                    now = self.now()
                    row = m.CostReservation(
                        id=new_id(),
                        company_id=principal.company_id,
                        user_id=owner,
                        run_kind=run_kind,
                        platform_run_id=platform_run_id,
                        period_start=start,
                        amount=reserve_amount,
                        status="reserved",
                        version=1,
                        request_id=request_id,
                        source="admission",
                        reason="",
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(row)
                    self._audit(
                        db,
                        principal,
                        action="cost_reservation_create",
                        object_type="reservation",
                        object_id=row.id,
                        detail={
                            "run_kind": run_kind,
                            "platform_run_id": platform_run_id,
                            "amount": reserve_amount,
                        },
                        request_id=request_id,
                    )
                return {"reservation": self.reservation_json(row), "reused": False}
            except IntegrityError:
                existing = store.reservation_by_run(db, principal.company_id, run_kind, platform_run_id)
                if existing is not None:
                    return {"reservation": self.reservation_json(existing, reused=True), "reused": True}
                _fail(409, "RESERVATION_CONFLICT", "预留写入冲突，请重试")

    def list_reservations(self, principal: Any) -> dict[str, Any]:
        self._require_admin(principal)
        with self._session() as db:
            return {
                "reservations": [
                    self.reservation_json(row)
                    for row in store.reservations(db, principal.company_id)
                ]
            }

    def reconcile(
        self,
        principal: Any,
        reservation_id: str,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_admin(principal)
        self._check_text(payload)
        action_map = {
            "settle": "settled",
            "release": "released",
            "unknown": "unknown",
            "conflict": "conflict",
        }
        target = action_map.get(payload.get("action"))
        if target is None:
            _fail(422, "VALIDATION_ERROR", "处理结果必须是 settle、release、unknown 或 conflict")
        evidence = str(payload.get("reason") or payload.get("evidence") or "")
        if target == "released" and not evidence:
            _fail(422, "VALIDATION_ERROR", "释放预留必须提供无调用的确认依据")
        idem = payload.get("request_id") or request_id or new_id()
        final_tokens = None
        if target == "settled":
            if payload.get("settled_tokens") is None:
                _fail(422, "VALIDATION_ERROR", "结算必须提供可信的 settled_tokens，unknown 不能按 0 处理")
            final_tokens = _integer(
                payload.get("settled_tokens"), field="settled_tokens", minimum=0
            )
        with self._session() as db:
            with db.begin():
                row = store.reservation_by_id(db, principal.company_id, reservation_id)
                if row is None:
                    _not_found("预留记录")
                terminal = {"settled", "released", "unknown", "conflict"}
                if row.request_id == idem and row.status in terminal:
                    return {"reservation": self.reservation_json(row, reused=True)}
                if row.status in terminal:
                    _fail(409, "RESERVATION_CONFLICT", "预留已处理，重复请求需使用原幂等键")
                quota = None
                if target in {"settled", "released"}:
                    quota = store.quota_for(db, principal.company_id, row.user_id, row.period_start)
                    if quota is None:
                        _not_found("账期额度")
                version = row.version
                if payload.get("reservation_version") is not None:
                    version = _integer(
                        payload["reservation_version"], field="reservation_version", minimum=1
                    )
                if target == "settled":
                    over = bool(final_tokens and final_tokens > row.amount)
                    values = {
                        "status": "settled",
                        "final_tokens": final_tokens,
                        "over_budget": over,
                    }
                    quota_values = {
                        "reserved_tokens": deduction_after_settlement(
                            quota.reserved_tokens, final_tokens or 0
                        ),
                        "settled_tokens": quota.settled_tokens + (final_tokens or 0),
                        "unsettled_count": max(0, quota.unsettled_count - 1),
                    }
                elif target == "released":
                    values = {"status": "released", "over_budget": False}
                    quota_values = {
                        "reserved_tokens": quota.reserved_tokens - row.amount,
                        "unsettled_count": max(0, quota.unsettled_count - 1),
                    }
                elif target == "conflict":
                    values = {"status": "conflict", "over_budget": False}
                    quota_values = {}
                else:
                    values = {"status": "unknown", "over_budget": False}
                    quota_values = {}
                changed = db.execute(
                    update(m.CostReservation)
                    .where(
                        m.CostReservation.id == row.id,
                        m.CostReservation.version == version,
                    )
                    .values(
                        **values,
                        request_id=idem,
                        source="manual_reconciled",
                        reason=safe_detail(evidence),
                        terminal_at=self.now(),
                        updated_at=self.now(),
                        version=version + 1,
                    )
                )
                if changed.rowcount != 1:
                    _fail(409, "RESERVATION_CONFLICT", "预留版本冲突，请重试")
                if quota_values:
                    quota_changed = db.execute(
                        update(m.EmployeeMonthQuota)
                        .where(
                            m.EmployeeMonthQuota.id == quota.id,
                            m.EmployeeMonthQuota.version == quota.version,
                        )
                        .values(
                            **quota_values,
                            version=quota.version + 1,
                            updated_at=self.now(),
                        )
                    )
                    if quota_changed.rowcount != 1:
                        _fail(409, "RESERVATION_CONFLICT", "额度版本冲突，请重试")
                self._audit(
                    db,
                    principal,
                    action="cost_reservation_reconcile",
                    object_type="reservation",
                    object_id=row.id,
                    detail={
                        "action": payload.get("action"),
                        "status": target,
                        "settled_tokens": final_tokens,
                        "reason": evidence,
                    },
                    request_id=idem,
                )
                db.refresh(row)
            return {"reservation": self.reservation_json(row)}

    # ------------------------------------------------------------------
    # Usage details, aggregation and audit
    # ------------------------------------------------------------------
    def record_usage_component(
        self,
        principal: Any,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a safe component breakdown; the canonical usage stays in chat/task usage."""
        self._check_text(payload)
        run_id = str(payload.get("run_id") or "")
        if not run_id:
            _fail(422, "VALIDATION_ERROR", "run_id 不能为空")
        component = str(payload.get("component") or "main")
        now = self.now()
        with self._session() as db:
            with db.begin():
                row = m.CostUsageDetail(
                    id=new_id(),
                    company_id=principal.company_id,
                    run_id=run_id,
                    run_kind=str(payload.get("run_kind") or "task"),
                    user_id=str(payload.get("user_id") or principal.user_id),
                    project_id=payload.get("project_id"),
                    agent_id=payload.get("agent_id"),
                    requested_model=payload.get("requested_model"),
                    reported_model=payload.get("reported_model"),
                    component=component,
                    coverage=str(payload.get("coverage") or "partial"),
                    raw_input=payload.get("raw_input"),
                    raw_output=payload.get("raw_output"),
                    raw_cache_read=payload.get("raw_cache_read"),
                    raw_cache_write=payload.get("raw_cache_write"),
                    normalized_input=payload.get("normalized_input"),
                    normalized_output=payload.get("normalized_output"),
                    source=payload.get("source"),
                    created_at=now,
                )
                db.add(row)
                self._audit(
                    db,
                    principal,
                    action="cost_usage_detail",
                    object_type="usage",
                    object_id=row.id,
                    detail={"run_id": run_id, "component": component},
                    request_id=request_id,
                )
            return {
                "id": row.id,
                "run_id": row.run_id,
                "component": row.component,
                "reported_model": row.reported_model,
            }

    @staticmethod
    def _price_snapshot(row: m.CostPriceVersion | None) -> PriceSnapshot | None:
        if (
            row is None
            or row.input_price is None
            or row.output_price is None
            or not row.currency
            or row.unit != "token"
        ):
            return None
        return PriceSnapshot(
            currency=row.currency,
            unit=row.unit,
            input_price=Decimal(str(row.input_price)),
            output_price=Decimal(str(row.output_price)),
            cache_read_price=(
                Decimal(str(row.cache_read_price)) if row.cache_read_price is not None else None
            ),
            cache_write_price=(
                Decimal(str(row.cache_write_price)) if row.cache_write_price is not None else None
            ),
            cache_read_in_input=row.cache_read_in_input,
            cache_write_in_input=row.cache_write_in_input,
            reasoning_in_output=row.reasoning_in_output,
            field_version=row.field_version,
        )

    @staticmethod
    def _usage_entry_from_row(row: Any, detail: m.CostUsageDetail | None) -> dict[str, Any]:
        aggregation = getattr(row, "aggregation", "unknown")
        if aggregation not in {"cumulative", "delta"} or not getattr(row, "source", None):
            total = aggregate_usage([], None)
        else:
            report = Usage(
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                cache_read_tokens=row.cache_read_tokens,
                cache_write_tokens=row.cache_write_tokens,
                cost_usd=float(row.cost) if getattr(row, "currency", None) == "USD" and row.cost is not None else None,
                source=row.source,
                cumulative=aggregation == "cumulative",
                notes=getattr(row, "price_version", None),
            )
            total = aggregate_usage([report], None)
        input_tokens = total.input_tokens
        output_tokens = total.output_tokens
        total_tokens = (
            input_tokens + output_tokens
            if input_tokens is not None and output_tokens is not None
            else None
        )
        unknown = total.aggregation == "unknown" or total_tokens is None
        partial = unknown and (
            input_tokens is not None or output_tokens is not None
        )
        source = getattr(row, "source", None)
        return {
            "usage_id": row.run_id,
            "run_id": row.run_id,
            "run_kind": detail.run_kind if detail else "unknown",
            "user_id": detail.user_id if detail else None,
            "project_id": detail.project_id if detail else None,
            "agent_id": detail.agent_id if detail else None,
            "cli": row.cli,
            "model": row.model,
            "requested_model": detail.requested_model if detail else None,
            "reported_model": detail.reported_model if detail else None,
            "aggregation": total.aggregation,
            "input_tokens": total.input_tokens,
            "output_tokens": total.output_tokens,
            "cache_read_tokens": total.cache_read_tokens,
            "cache_write_tokens": total.cache_write_tokens,
            "source": total.source,
            "total_tokens": total_tokens,
            "cli_reported_cost": _money(row.cost),
            "cost": _number(row.cost),
            "currency": row.currency,
            "cost_source": row.cost_source,
            "estimated": bool(row.is_estimated),
            "mock": bool(source and "mock" in source.lower()),
            "unknown": unknown,
            "partial": partial,
            "reason": "missing_usage" if unknown else None,
            "created_at": _iso(detail.created_at) if detail else None,
        }

    def usage(self, principal: Any, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        filters = filters or {}
        if not principal.is_company_admin:
            if filters.get("user_id") and filters["user_id"] != principal.user_id:
                _fail(403, "FORBIDDEN", "员工只能查看自己的用量")
            filters = {**filters, "user_id": principal.user_id}
        start = _parse_time(filters.get("from"), field="from")
        end = _parse_time(filters.get("to"), field="to")
        limit = _integer(filters.get("limit", PAGE_DEFAULT), field="limit", minimum=1)
        limit = min(limit, PAGE_MAX)
        with self._session() as db:
            details = store.usage_details(
                db,
                principal.company_id,
                user_id=filters.get("user_id"),
                project_id=filters.get("project_id"),
                agent_id=filters.get("agent_id"),
                model=filters.get("model"),
                start=start,
                end=end,
                limit=limit,
            )
            by_run = {row.run_id: row for row in details}
            entries: list[dict[str, Any]] = []
            estimates: list[CostEstimate] = []

            # Canonical usage rows are included only when they have a scoped
            # detail record; chat/task usage tables carry no company_id yet.
            run_ids = set(by_run)
            for table in (ChatUsage, TaskUsage):
                for row in db.scalars(select(table)).all():
                    if row.run_id not in run_ids:
                        continue
                    detail = by_run[row.run_id]
                    entry = self._usage_entry_from_row(row, detail)
                    price_row = store.latest_price(
                        db, principal.company_id, row.model or "", at=detail.created_at
                    )
                    estimate = estimate_cost(
                        self._price_snapshot(price_row),
                        input_tokens=row.input_tokens,
                        output_tokens=row.output_tokens,
                        cache_read_tokens=row.cache_read_tokens,
                        cache_write_tokens=row.cache_write_tokens,
                    )
                    entry["estimated_cost"] = _money(estimate.amount)
                    entry["estimated_currency"] = estimate.currency
                    entry["missing"] = list(estimate.missing)
                    entry["price_version"] = price_row.version if price_row else None
                    entries.append(entry)
                    estimates.append(estimate)
        token_summary = summarize_tokens(entry["input_tokens"] for entry in entries)
        cost_summary = summarize_estimates(estimates)
        return {
            "usage": entries,
            "summary": {
                "input_tokens": token_summary,
                "cost": cost_summary,
            },
        }

    def audit(self, principal: Any, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require_admin(principal)
        filters = filters or {}
        start = _parse_time(filters.get("from"), field="from")
        end = _parse_time(filters.get("to"), field="to")
        limit = _integer(filters.get("limit", PAGE_DEFAULT), field="limit", minimum=1)
        with self._session() as db:
            rows = store.audit_events(
                db,
                principal.company_id,
                action=filters.get("action"),
                actor=filters.get("actor"),
                start=start,
                end=end,
                limit=min(limit, PAGE_MAX),
            )
            return {"events": [self.audit_json(row) for row in rows]}
