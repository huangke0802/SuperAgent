"""Pure time-rule tests; no database or wall-clock changes needed."""

from __future__ import annotations

from datetime import datetime

import pytest

from app.automation.errors import AutomationError
from app.automation.schedule import (
    Rule,
    parse_cron,
    parse_once,
    parse_timezone,
    preview_points,
    upcoming,
    validate_rule,
)


def test_once_keeps_the_explicit_offset_and_rejects_bad_ones() -> None:
    _, zone = parse_timezone("Asia/Shanghai")
    now = datetime(2026, 1, 1, 0, 0)
    utc = parse_once("2026-01-02T09:00:00+08:00", zone, now)
    assert utc == datetime(2026, 1, 2, 1, 0)

    with pytest.raises(AutomationError) as wrong:
        parse_once("2026-01-02T09:00:00+00:00", zone, now)
    assert wrong.value.data["errors"][0]["type"] == "invalid_offset"

    with pytest.raises(AutomationError) as past:
        parse_once("2025-12-31T09:00:00+08:00", zone, now)
    assert past.value.data["errors"][0]["type"] == "in_the_past"


def test_daily_cron_uses_the_plans_timezone() -> None:
    rule = Rule(type="recurring", timezone="Asia/Shanghai", cron="0 9 * * *")
    points = upcoming(rule, datetime(2026, 1, 1, 0, 0), 3)
    assert points == [
        datetime(2026, 1, 1, 1, 0),
        datetime(2026, 1, 2, 1, 0),
        datetime(2026, 1, 3, 1, 0),
    ]
    preview = preview_points(rule, datetime(2026, 1, 1, 0, 0), 2)
    assert preview[0]["utc"] == "2026-01-01T01:00:00.000000Z"
    assert preview[0]["local"] == "2026-01-01T09:00:00+08:00"


def test_day_and_weekday_use_or_semantics() -> None:
    fields = parse_cron("0 9 1 * 1")
    assert fields.matches(datetime(2026, 1, 5, 9, 0))  # Monday
    assert fields.matches(datetime(2026, 2, 1, 9, 0))  # first of the month
    assert not fields.matches(datetime(2026, 2, 3, 9, 0))


def test_dst_skip_and_repeat_are_walked_on_the_utc_timeline() -> None:
    skipped = Rule(type="recurring", timezone="America/New_York", cron="30 2 * * *")
    first = upcoming(skipped, datetime(2026, 3, 8, 0, 0), 1)[0]
    assert first == datetime(2026, 3, 9, 6, 30)  # 2026-03-08 02:30 local does not exist

    repeated = Rule(type="recurring", timezone="America/New_York", cron="30 1 * * *")
    points = upcoming(repeated, datetime(2026, 11, 1, 0, 0), 3)
    assert points[:2] == [datetime(2026, 11, 1, 5, 30), datetime(2026, 11, 1, 6, 30)]


def test_impossible_schedule_is_rejected() -> None:
    rule = Rule(type="recurring", timezone="UTC", cron="0 0 30 2 *")
    with pytest.raises(AutomationError) as error:
        validate_rule(rule, datetime(2026, 1, 1, 0, 0))
    assert error.value.code == "SCHEDULE_EXHAUSTED"


@pytest.mark.parametrize(
    "expression",
    ["* * * *", "* * * * * *", "*/0 * * * *", "5-1 * * * *", "0 9 L * *"],
)
def test_invalid_cron_is_rejected(expression: str) -> None:
    with pytest.raises(AutomationError):
        parse_cron(expression)
