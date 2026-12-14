from __future__ import annotations

from datetime import datetime, timezone

from app.cost.quota_math import can_reserve, deduction_after_settlement, period_for


def test_zero_is_not_unlimited() -> None:
    assert can_reserve(
        monthly_limit=0,
        unlimited=False,
        settled_tokens=0,
        reserved_tokens=0,
        amount=1,
    ) is False
    assert can_reserve(
        monthly_limit=0,
        unlimited=True,
        settled_tokens=999,
        reserved_tokens=999,
        amount=1,
    ) is True


def test_concurrent_reservation_invariant() -> None:
    params = {
        "monthly_limit": 100,
        "unlimited": False,
        "settled_tokens": 0,
        "reserved_tokens": 80,
    }
    assert can_reserve(amount=19, **params) is True
    assert can_reserve(amount=21, **params) is False


def test_cross_month_run_stays_in_reservation_period() -> None:
    now = datetime(2026, 1, 31, 23, 30, tzinfo=timezone.utc)
    period = period_for(now, "Asia/Shanghai")
    assert period.start == datetime(2026, 1, 31, 16, 0)
    assert period.end == datetime(2026, 2, 28, 16, 0)
    assert period.timezone_name == "Asia/Shanghai"


def test_unknown_timezone_falls_back_to_utc() -> None:
    period = period_for(datetime(2026, 6, 15), "Not/AZone")
    assert period.timezone_name == "UTC"
    assert period.start == datetime(2026, 6, 1)


def test_settlement_never_increases_reservation() -> None:
    assert deduction_after_settlement(100, 120) == 0
    assert deduction_after_settlement(100, 40) == 60
