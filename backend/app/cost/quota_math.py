"""Pure quota arithmetic and billing-period helpers.

Database locking and uniqueness live in the service layer; these helpers only
make the invariants explicit and testable. All returned datetimes are naive UTC
to match the project's MySQL DATETIME(6) convention.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class BillingPeriod:
    start: datetime
    end: datetime
    timezone_name: str


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def period_for(now: datetime, timezone_name: str = "UTC") -> BillingPeriod:
    """Return the billing period containing `now` in the company's IANA zone."""
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
        timezone_name = "UTC"
    local = now.replace(tzinfo=timezone.utc).astimezone(zone)
    start_local = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start_local.month == 12:
        end_local = start_local.replace(year=start_local.year + 1, month=1)
    else:
        end_local = start_local.replace(month=start_local.month + 1)
    return BillingPeriod(_naive_utc(start_local), _naive_utc(end_local), timezone_name)


def can_reserve(
    *,
    monthly_limit: int | None,
    unlimited: bool,
    settled_tokens: int,
    reserved_tokens: int,
    amount: int,
) -> bool:
    """Decide whether a new reservation fits. `unlimited` is explicit."""
    if amount < 0 or settled_tokens < 0 or reserved_tokens < 0:
        return False
    if unlimited:
        return True
    if monthly_limit is None or monthly_limit < 0:
        return False
    return settled_tokens + reserved_tokens + amount <= monthly_limit


def deduction_after_settlement(reserved_tokens: int, actual_tokens: int) -> int:
    """Reduce the outstanding reservation by the trusted final token count."""
    return max(0, reserved_tokens - max(0, actual_tokens))
