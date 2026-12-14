"""Deterministic, rule-based model selection.

No model call is made here. Every rejection carries a stable reason code and
never includes private task text, credentials or raw vendor errors.
"""

from __future__ import annotations

from dataclasses import dataclass

TIER_ORDER = {"economy": 0, "standard": 1, "high": 2}


@dataclass(frozen=True)
class Candidate:
    id: str
    cli_key: str
    model_id: str
    tier: str
    rank: int
    task_types: frozenset[str]
    enabled: bool = True
    permission_ok: bool = True
    capability_ok: bool = True
    data_scopes: frozenset[str] = frozenset({"company"})


@dataclass(frozen=True)
class RoutingRule:
    task_type: str
    default_tier: str
    allowed_tiers: frozenset[str]
    default_chat_candidate_id: str | None = None
    allow_user_selection: bool = True
    rule_version: str = "rule-1"


@dataclass(frozen=True)
class RoutingChoice:
    selected: Candidate | None
    reason_code: str
    source: str
    excluded: tuple[str, ...]
    rule_version: str


def _eligible(
    candidate: Candidate, *, task_type: str, data_scope: str
) -> tuple[bool, str | None]:
    if not candidate.enabled:
        return False, "candidate_disabled"
    if not candidate.permission_ok:
        return False, "candidate_not_permitted"
    if not candidate.capability_ok:
        return False, "cli_capability_unsupported"
    if task_type not in candidate.task_types:
        return False, "task_type_unsupported"
    if data_scope not in candidate.data_scopes:
        return False, "data_scope_unsupported"
    if candidate.tier not in TIER_ORDER:
        return False, "tier_unknown"
    return True, None


def choose_candidate(
    candidates: list[Candidate],
    rule: RoutingRule,
    *,
    task_type: str,
    requested_model: str | None = None,
    session_binding: str | None = None,
    data_scope: str = "company",
) -> RoutingChoice:
    """Choose one candidate or a safe rejection reason. No fallback to pinning."""
    excluded: list[str] = []
    pool: list[Candidate] = []
    for item in candidates:
        ok, reason = _eligible(item, task_type=task_type, data_scope=data_scope)
        if ok:
            pool.append(item)
        elif reason:
            excluded.append(f"{item.id}:{reason}")
    if not pool:
        return RoutingChoice(None, "NO_MODEL_CANDIDATE", "none", tuple(excluded), rule.rule_version)

    by_id = {item.id: item for item in pool}
    if requested_model:
        if not rule.allow_user_selection:
            return RoutingChoice(
                None, "MODEL_NOT_ALLOWED", "pinned", tuple(excluded), rule.rule_version
            )
        pinned = by_id.get(requested_model)
        if pinned is None:
            return RoutingChoice(
                None, "MODEL_NOT_ALLOWED", "pinned", tuple(excluded), rule.rule_version
            )
        return RoutingChoice(pinned, "PINNED_CANDIDATE", "pinned", tuple(excluded), rule.rule_version)

    if session_binding:
        bound = by_id.get(session_binding)
        if bound is None:
            return RoutingChoice(
                None,
                "SESSION_REBIND_REQUIRED",
                "session",
                tuple(excluded),
                rule.rule_version,
            )
        return RoutingChoice(bound, "SESSION_CANDIDATE", "session", tuple(excluded), rule.rule_version)

    if task_type == "chat" and rule.default_chat_candidate_id:
        chat = by_id.get(rule.default_chat_candidate_id)
        if chat is not None:
            return RoutingChoice(chat, "DEFAULT_CHAT_CANDIDATE", "rule", tuple(excluded), rule.rule_version)

    required = TIER_ORDER.get(rule.default_tier, TIER_ORDER["standard"])
    allowed = {
        TIER_ORDER[tier]
        for tier in rule.allowed_tiers
        if tier in TIER_ORDER and TIER_ORDER[tier] >= required
    }
    matches = [item for item in pool if TIER_ORDER[item.tier] in allowed]
    if not matches:
        return RoutingChoice(
            None, "NO_MODEL_CANDIDATE", "rule", tuple(excluded), rule.rule_version
        )
    chosen = min(matches, key=lambda item: (TIER_ORDER[item.tier], item.rank, item.id))
    return RoutingChoice(chosen, "RULE_TIER_CANDIDATE", "rule", tuple(excluded), rule.rule_version)
