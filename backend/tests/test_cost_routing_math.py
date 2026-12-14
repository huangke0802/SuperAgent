from __future__ import annotations

from app.cost.routing_math import Candidate, RoutingRule, choose_candidate

ECONOMY = Candidate("c1", "cli-a", "m1", "economy", 1, frozenset({"chat", "task"}))
STANDARD = Candidate("c2", "cli-a", "m2", "standard", 1, frozenset({"chat", "task"}))
HIGH = Candidate("c3", "cli-b", "m3", "high", 1, frozenset({"task"}))
RULE = RoutingRule(
    "task", "standard", frozenset({"standard", "high"}), rule_version="rule-7"
)


def test_standard_rule_does_not_fall_below_required_tier() -> None:
    choice = choose_candidate([ECONOMY, STANDARD, HIGH], RULE, task_type="task")
    assert choice.selected == STANDARD
    assert choice.reason_code == "RULE_TIER_CANDIDATE"


def test_higher_tier_is_used_when_standard_is_unavailable() -> None:
    choice = choose_candidate([ECONOMY, HIGH], RULE, task_type="task")
    assert choice.selected == HIGH


def test_pinned_candidate_outside_scope_is_rejected_without_fallback() -> None:
    choice = choose_candidate(
        [ECONOMY, STANDARD], RULE, task_type="task", requested_model="missing"
    )
    assert choice.selected is None
    assert choice.reason_code == "MODEL_NOT_ALLOWED"


def test_disabled_candidate_is_excluded_with_safe_reason() -> None:
    disabled = Candidate("c4", "cli-a", "m4", "standard", 0, frozenset({"task"}), enabled=False)
    choice = choose_candidate([disabled, STANDARD], RULE, task_type="task")
    assert choice.selected == STANDARD
    assert "c4:candidate_disabled" in choice.excluded


def test_session_binding_change_requires_explicit_rebind() -> None:
    choice = choose_candidate(
        [STANDARD], RULE, task_type="task", session_binding="old-candidate"
    )
    assert choice.selected is None
    assert choice.reason_code == "SESSION_REBIND_REQUIRED"


def test_chat_prefers_bound_then_default_candidate() -> None:
    chat_rule = RoutingRule(
        "chat",
        "standard",
        frozenset({"standard"}),
        default_chat_candidate_id="c2",
        rule_version="rule-8",
    )
    bound = choose_candidate(
        [ECONOMY, STANDARD], chat_rule, task_type="chat", session_binding="c2"
    )
    assert bound.selected == STANDARD
    assert bound.reason_code == "SESSION_CANDIDATE"

    default = choose_candidate([ECONOMY, STANDARD], chat_rule, task_type="chat")
    assert default.selected == STANDARD
    assert default.reason_code == "DEFAULT_CHAT_CANDIDATE"


def test_no_candidate_when_all_are_excluded() -> None:
    forbidden = Candidate(
        "c5", "cli-a", "m5", "standard", 1, frozenset({"task"}), permission_ok=False
    )
    choice = choose_candidate([forbidden], RULE, task_type="task")
    assert choice.selected is None
    assert choice.reason_code == "NO_MODEL_CANDIDATE"
