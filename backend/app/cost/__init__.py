"""Cost control, routing and audit primitives for section 15."""

from .errors import CostError
from .redaction import (
    RedactionResult,
    RedactingBuffer,
    redact,
    safe_detail,
)
from .sensitive import check_runtime_text, check_submitted_text
from .pricing import CostEstimate, PriceSnapshot, estimate_cost, summarize_estimates
from .quota_math import BillingPeriod, can_reserve, deduction_after_settlement, period_for
from .routing_math import Candidate, RoutingChoice, RoutingRule, choose_candidate
from .usage_math import NormalizedTokens, baseline_delta, normalize_tokens, summarize_tokens

__all__ = [
    "CostError",
    "RedactionResult",
    "RedactingBuffer",
    "redact",
    "safe_detail",
    "check_runtime_text",
    "check_submitted_text",
    "CostEstimate",
    "PriceSnapshot",
    "estimate_cost",
    "summarize_estimates",
    "BillingPeriod",
    "can_reserve",
    "deduction_after_settlement",
    "period_for",
    "Candidate",
    "RoutingChoice",
    "RoutingRule",
    "choose_candidate",
    "NormalizedTokens",
    "baseline_delta",
    "normalize_tokens",
    "summarize_tokens",
]
