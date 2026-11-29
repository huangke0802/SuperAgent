"""Time rules for Automation.

All stored times are naive UTC. Recurring Cron fields are interpreted in the
plan's IANA timezone, but the search walks the UTC minute timeline: a local
minute skipped by a spring-forward jump has no UTC point and never fires, while
a minute repeated by a fall-back jump has two distinct UTC points and may fire
twice, once per offset.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..chat.storage import iso
from .errors import AutomationError

UTC = timezone.utc
MAX_UPCOMING = 3
LOOKAHEAD_YEARS = 5
_MINUTE = timedelta(minutes=1)
_LOOKAHEAD = timedelta(days=366 * LOOKAHEAD_YEARS)


def _invalid(loc: list[str], kind: str) -> AutomationError:
    return AutomationError(
        422,
        "VALIDATION_ERROR",
        "时间规则不完整或格式不正确",
        {"errors": [{"loc": loc, "type": kind}]},
    )


@dataclass(frozen=True)
class CronFields:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    days_any: bool
    weekdays_any: bool

    def matches(self, local: datetime) -> bool:
        if local.minute not in self.minutes or local.hour not in self.hours:
            return False
        if local.month not in self.months:
            return False
        # Python Monday=0; Cron Sunday=0 (and 7 is accepted as Sunday too).
        cron_weekday = (local.weekday() + 1) % 7
        day = local.day in self.days
        weekday = cron_weekday in self.weekdays
        if self.days_any and self.weekdays_any:
            return True
        if self.days_any:
            return weekday
        if self.weekdays_any:
            return day
        # Both restricted: standard Cron OR semantics.
        return day or weekday


@dataclass(frozen=True)
class Rule:
    type: str
    timezone: str
    run_at: datetime | None = None
    cron: str | None = None


def parse_timezone(value: object, loc: list[str] | None = None) -> tuple[str, ZoneInfo]:
    where = loc or ["timezone"]
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 64:
        raise _invalid(where, "string_type")
    name = value.strip()
    try:
        return name, ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise _invalid(where, "invalid") from None


def _number(value: str, low: int, high: int) -> int:
    if not value.isdigit():
        raise ValueError("not a number")
    number = int(value)
    if number < low or number > high:
        raise ValueError("out of range")
    return number


def _parse_field(value: str, low: int, high: int, name: str, cron: str) -> set[int]:
    if not value.strip():
        raise _invalid(["cron"], "invalid")
    values: set[int] = set()
    for part in value.split(","):
        item = part.strip()
        if not item:
            raise _invalid(["cron"], "invalid")
        base, separator, step_text = item.partition("/")
        step = 1
        if separator:
            if not step_text.isdigit() or int(step_text) < 1:
                raise _invalid(["cron"], "invalid")
            step = int(step_text)
        base = base.strip()
        if not base:
            raise _invalid(["cron"], "invalid")
        try:
            if base == "*":
                start, end = low, high
            elif "-" in base:
                first, _, last = base.partition("-")
                start = _number(first.strip(), low, high)
                end = _number(last.strip(), low, high)
                if start > end:
                    raise ValueError("reversed range")
            else:
                start = end = _number(base, low, high)
        except ValueError:
            raise _invalid(["cron"], "invalid") from None
        values.update(range(start, end + 1, step))
    if not values:
        raise _invalid(["cron"], "invalid")
    return values


def parse_cron(value: object, loc: list[str] | None = None) -> CronFields:
    where = loc or ["cron"]
    if not isinstance(value, str) or not value.strip():
        raise _invalid(where, "string_type")
    fields = value.split()
    if len(fields) != 5:
        # No seconds, no year, no non-standard extensions.
        raise _invalid(where, "invalid")
    minutes = _parse_field(fields[0], 0, 59, "minute", value)
    hours = _parse_field(fields[1], 0, 23, "hour", value)
    days = _parse_field(fields[2], 1, 31, "day", value)
    months = _parse_field(fields[3], 1, 12, "month", value)
    weekdays = _parse_field(fields[4], 0, 7, "weekday", value)
    return CronFields(
        minutes=frozenset(minutes),
        hours=frozenset(hours),
        days=frozenset(days),
        months=frozenset(months),
        weekdays=frozenset(0 if day == 7 else day for day in weekdays),
        days_any=fields[2] == "*",
        weekdays_any=fields[4] == "*",
    )


def parse_once(value: object, zone: ZoneInfo, now: datetime, loc: list[str] | None = None) -> datetime:
    where = loc or ["run_at"]
    if not isinstance(value, str) or not value.strip():
        raise _invalid(where, "string_type")
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise _invalid(where, "invalid") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise _invalid(where, "missing_offset")
    utc = parsed.astimezone(UTC).replace(tzinfo=None)
    local = utc.replace(tzinfo=UTC).astimezone(zone)
    # A wrong offset, a nonexistent local time or an impossible date cannot be
    # represented by the same UTC instant in this timezone.
    if local.utcoffset() != parsed.utcoffset():
        raise _invalid(where, "invalid_offset")
    if utc <= now:
        raise _invalid(where, "in_the_past")
    return utc


def _next_points(
    fields: CronFields,
    zone: ZoneInfo,
    after: datetime,
    count: int,
) -> list[datetime]:
    cursor = after.replace(second=0, microsecond=0) + _MINUTE
    end = after + _LOOKAHEAD
    points: list[datetime] = []
    while cursor <= end:
        local = cursor.replace(tzinfo=UTC).astimezone(zone).replace(tzinfo=None)
        if fields.matches(local):
            points.append(cursor)
            if len(points) == count:
                break
        cursor += _MINUTE
    return points


def upcoming(rule: Rule, after: datetime, count: int = MAX_UPCOMING) -> list[datetime]:
    """Strictly after `after`; at most `count` points."""
    if count <= 0:
        return []
    _, zone = parse_timezone(rule.timezone)
    if rule.type == "once":
        return [rule.run_at] if rule.run_at is not None and rule.run_at > after else []
    if rule.type != "recurring":
        raise _invalid(["type"], "literal_error")
    if not rule.cron:
        raise _invalid(["cron"], "string_type")
    return _next_points(parse_cron(rule.cron), zone, after, count)


def validate_rule(rule: Rule, after: datetime) -> datetime | None:
    """Validate a schedule and return its first future point, if any."""
    points = upcoming(rule, after, 1)
    if rule.type == "recurring" and not points:
        raise AutomationError(
            422, "SCHEDULE_EXHAUSTED", "五年内找不到下一个有效计划点"
        )
    return points[0] if points else None


def preview_points(rule: Rule, after: datetime, count: int = MAX_UPCOMING) -> list[dict[str, str]]:
    _, zone = parse_timezone(rule.timezone)
    return [
        {
            "utc": iso(point),
            "local": point.replace(tzinfo=UTC).astimezone(zone).isoformat(timespec="seconds"),
        }
        for point in upcoming(rule, after, count)
    ]
