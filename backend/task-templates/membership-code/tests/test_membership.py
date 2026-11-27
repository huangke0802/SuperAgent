"""Sample tests that come with the template. Extend them; do not delete them."""

from __future__ import annotations

from datetime import date

from membership import Membership


def test_active_on_the_last_day() -> None:
    membership = Membership("m-001", date(2026, 12, 31))
    assert membership.is_active(date(2026, 12, 31))


def test_expired_the_day_after() -> None:
    membership = Membership("m-001", date(2026, 12, 31))
    assert not membership.is_active(date(2027, 1, 1))
