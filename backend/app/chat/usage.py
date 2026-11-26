from __future__ import annotations

from dataclasses import dataclass

from ..runtime.contracts import Usage

_TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)


@dataclass(frozen=True)
class UsageTotal:
    """The usage of one run. `None` always means "not reported", never zero."""

    aggregation: str  # cumulative | delta | unknown
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost: float | None = None
    currency: str | None = None
    cost_source: str | None = None
    is_estimated: bool = False
    price_source: str | None = None
    price_version: str | None = None
    source: str | None = None

    @property
    def reported(self) -> bool:
        return self.aggregation != "unknown" and self.source is not None

    def payload(self) -> dict[str, object]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "source": self.source,
            "cost": None if self.cost is None else float(self.cost),
            "currency": self.currency,
            "cost_source": self.cost_source,
            "estimated": self.is_estimated,
            "price_source": self.price_source,
            "price_version": self.price_version,
        }


def _sources(items: list[Usage]) -> str | None:
    names = []
    for item in items:
        if item.source and item.source not in names:
            names.append(item.source)
    return ";".join(names) if names else None


def _total_from(item: Usage, source: str | None) -> UsageTotal:
    return UsageTotal(
        aggregation="cumulative",
        input_tokens=item.input_tokens,
        output_tokens=item.output_tokens,
        cache_read_tokens=item.cache_read_tokens,
        cache_write_tokens=item.cache_write_tokens,
        cost=item.cost_usd,
        currency="USD" if item.cost_usd is not None else None,
        cost_source=item.source,
        # Claude reports a client-side estimate, not a billed amount.
        is_estimated=bool(item.source and item.source.startswith("claude")),
        price_source=item.source,
        price_version=(item.notes or "")[:255] or None,
        source=source,
    )


def aggregate_usage(reports: list[Usage], final: Usage | None) -> UsageTotal:
    """Turn the usage reports of one run into a single total.

    Cumulative reports describe "so far": keep the last one, never add them.
    Delta reports describe "this piece": add them. Mixing both, or a report
    without a declared kind, is ambiguous: the numbers are left unknown.
    """
    items = list(reports) + ([final] if final is not None else [])
    source = _sources(items)
    if not items:
        return UsageTotal(aggregation="unknown")
    cumulative = [item for item in items if item.cumulative]
    delta = [item for item in items if not item.cumulative]

    if cumulative and not delta:
        # The final report is the most authoritative "so far" value.
        chosen = final if final is not None and final.cumulative else cumulative[-1]
        return _total_from(chosen, source)

    if delta and not cumulative:
        values: dict[str, int | None] = {}
        for field in _TOKEN_FIELDS:
            numbers = [getattr(item, field) for item in delta]
            values[field] = sum(numbers) if all(n is not None for n in numbers) else None
        costs = [item.cost_usd for item in delta]
        cost = float(sum(costs)) if all(c is not None for c in costs) else None
        return UsageTotal(
            aggregation="delta",
            currency="USD" if cost is not None else None,
            cost=cost,
            cost_source=source,
            is_estimated=any(item.source and item.source.startswith("claude") for item in delta),
            price_version=(delta[-1].notes or "")[:255] or None,
            source=source,
            **values,
        )

    return UsageTotal(aggregation="unknown", source=source)
