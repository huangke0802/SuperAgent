from __future__ import annotations

from decimal import Decimal

from app.cost.pricing import CostEstimate, PriceSnapshot, estimate_cost, summarize_estimates

PRICE = PriceSnapshot(
    currency="CNY",
    unit="token",
    input_price=Decimal("0.0001"),
    output_price=Decimal("0.0002"),
    cache_read_in_input=True,
    cache_write_in_input=True,
    reasoning_in_output=True,
    field_version="v1",
)


def test_cache_in_input_is_not_added_twice() -> None:
    estimate = estimate_cost(
        PRICE,
        input_tokens=1000,
        output_tokens=500,
        cache_read_tokens=800,
        cache_write_tokens=100,
    )
    assert estimate.amount == Decimal("0.2")
    assert estimate.currency == "CNY"


def test_unknown_tokens_are_not_zero() -> None:
    estimate = estimate_cost(PRICE, input_tokens=None, output_tokens=10)
    assert estimate.amount is None
    assert "input_tokens" in estimate.missing


def test_unknown_field_semantics_block_estimation() -> None:
    price = PriceSnapshot("CNY", "token", Decimal("1"), Decimal("1"))
    estimate = estimate_cost(price, input_tokens=1, output_tokens=1)
    assert estimate.amount is None
    assert "field_semantics" in estimate.missing


def test_separate_cache_pricing_requires_known_price() -> None:
    price = PriceSnapshot(
        "CNY",
        "token",
        Decimal("1"),
        Decimal("1"),
        cache_read_in_input=False,
        cache_write_in_input=True,
        reasoning_in_output=True,
    )
    estimate = estimate_cost(price, input_tokens=1, output_tokens=1, cache_read_tokens=3)
    assert estimate.amount is None
    assert "cache_read_price" in estimate.missing


def test_summary_keeps_unknown_count_and_mixed_currency() -> None:
    summary = summarize_estimates(
        [
            CostEstimate(Decimal("1"), "CNY", ()),
            CostEstimate(None, None, ("price_version",)),
        ]
    )
    assert summary["state"] == "partial"
    assert summary["known_total"] == Decimal("1")
    assert summary["unknown_count"] == 1

    mixed = summarize_estimates(
        [CostEstimate(Decimal("1"), "CNY", ()), CostEstimate(Decimal("2"), "USD", ())]
    )
    assert mixed["known_total"] is None
    assert mixed["reason"] == "mixed_currency"
