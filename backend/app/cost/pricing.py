"""Deterministic cost estimation from immutable price snapshots.

This module never calls a vendor and never guesses a missing value. A price is
produced only when the token fields, their semantics, unit and currency are all
known. Decimal arithmetic keeps monetary values out of binary floats.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable


@dataclass(frozen=True)
class PriceSnapshot:
    currency: str
    unit: str
    input_price: Decimal
    output_price: Decimal
    cache_read_price: Decimal | None = None
    cache_write_price: Decimal | None = None
    # Semantic flags must be explicit. `None` means unknown, never false.
    cache_read_in_input: bool | None = None
    cache_write_in_input: bool | None = None
    reasoning_in_output: bool | None = None
    field_version: str = "unknown"


@dataclass(frozen=True)
class CostEstimate:
    amount: Decimal | None
    currency: str | None
    missing: tuple[str, ...]


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _integer(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (ValueError, TypeError):
        return None
    return number if number >= 0 else None


def estimate_cost(
    price: PriceSnapshot | None,
    *,
    input_tokens: Any = None,
    output_tokens: Any = None,
    cache_read_tokens: Any = None,
    cache_write_tokens: Any = None,
) -> CostEstimate:
    """Return a bounded estimate or `None` with safe missing reasons."""
    missing: list[str] = []
    if price is None:
        return CostEstimate(None, None, ("price_version",))
    if not price.currency or price.unit != "token":
        missing.append("currency_or_unit")
    if price.cache_read_in_input is None or price.reasoning_in_output is None:
        missing.append("field_semantics")

    inputs = _integer(input_tokens)
    outputs = _integer(output_tokens)
    reads = _integer(cache_read_tokens)
    writes = _integer(cache_write_tokens)
    if inputs is None:
        missing.append("input_tokens")
    if outputs is None:
        missing.append("output_tokens")
    if missing:
        return CostEstimate(None, None, tuple(missing))

    amount = inputs * price.input_price + outputs * price.output_price
    if reads is not None and price.cache_read_in_input is False:
        if price.cache_read_price is None:
            missing.append("cache_read_price")
        else:
            amount += reads * price.cache_read_price
    if writes is not None and price.cache_write_in_input is False:
        if price.cache_write_price is None:
            missing.append("cache_write_price")
        else:
            amount += writes * price.cache_write_price
    if missing:
        return CostEstimate(None, None, tuple(missing))
    return CostEstimate(amount, price.currency, ())


def summarize_estimates(estimates: Iterable[CostEstimate]) -> dict[str, Any]:
    """Aggregate known subtotals without treating unknown values as zero."""
    known: list[CostEstimate] = []
    unknown_count = 0
    for item in estimates:
        if item.amount is None:
            unknown_count += 1
        else:
            known.append(item)
    currencies = {item.currency for item in known}
    if len(currencies) > 1:
        return {
            "state": "partial",
            "known_total": None,
            "currency": None,
            "unknown_count": unknown_count + len(known),
            "reason": "mixed_currency",
        }
    total = sum((item.amount or Decimal(0) for item in known), Decimal(0))
    return {
        "state": "partial" if unknown_count else "complete",
        "known_total": total if known else None,
        "currency": next(iter(currencies)) if currencies else None,
        "unknown_count": unknown_count,
        "reason": None,
    }
