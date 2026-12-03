"""Periods people ask about, resolved to exact date ranges in Swiss time.

Absolute:  2026  2026-Q3  2026-10  2026-W14  2026-10-05  and ranges A..B of these
Relative:  today  yesterday  this_week  last_week  this_month  last_month
           this_quarter  last_quarter  this_year  last_year  year_to_date
           last_7_days  last_30_days  last_90_days  last_12_months

Relative periods count from the data's reference date, never the wall clock: the
Swiss date of the latest load's as-of time. A synthetic snapshot as of 2026-12-01
00:00 answers "last month" with November 2026, whatever day it is asked. Every
answer states the resolved range, so the reader sees what was counted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta


class PeriodError(ValueError):
    pass


@dataclass(frozen=True)
class Period:
    text: str          # as given
    start: date        # first day, inclusive
    end: date          # day after the last day (exclusive)

    @property
    def last_day(self) -> date:
        return self.end - timedelta(days=1)

    def describe(self) -> str:
        if self.end - self.start == timedelta(days=1):
            return self.start.isoformat()
        return f"{self.start.isoformat()} to {self.last_day.isoformat()}"


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def _quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def _absolute(text: str) -> tuple[date, date]:
    t = text.strip().upper()
    if m := re.fullmatch(r"(\d{4})", t):
        y = int(m[1])
        return date(y, 1, 1), date(y + 1, 1, 1)
    if m := re.fullmatch(r"(\d{4})-Q([1-4])", t):
        start = date(int(m[1]), 3 * (int(m[2]) - 1) + 1, 1)
        return start, _add_months(start, 3)
    if m := re.fullmatch(r"(\d{4})-(\d{2})", t):
        if not 1 <= int(m[2]) <= 12:
            raise PeriodError(f"no month {m[2]}")
        start = date(int(m[1]), int(m[2]), 1)
        return start, _add_months(start, 1)
    if m := re.fullmatch(r"(\d{4})-W(\d{2})", t):
        try:
            start = date.fromisocalendar(int(m[1]), int(m[2]), 1)
        except ValueError as e:
            raise PeriodError(f"no ISO week {t}") from e
        return start, start + timedelta(days=7)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        try:
            d = date.fromisoformat(t)
        except ValueError as e:
            raise PeriodError(f"no date {t}") from e
        return d, d + timedelta(days=1)
    raise PeriodError(f"unknown period {text!r}")


def _relative(key: str, today: date) -> tuple[date, date] | None:
    week = today - timedelta(days=today.weekday())
    month = _month_start(today)
    quarter = _quarter_start(today)
    table = {
        "today": (today, today + timedelta(days=1)),
        "yesterday": (today - timedelta(days=1), today),
        "this_week": (week, week + timedelta(days=7)),
        "last_week": (week - timedelta(days=7), week),
        "this_month": (month, _add_months(month, 1)),
        "last_month": (_add_months(month, -1), month),
        "this_quarter": (quarter, _add_months(quarter, 3)),
        "last_quarter": (_add_months(quarter, -3), quarter),
        "this_year": (date(today.year, 1, 1), date(today.year + 1, 1, 1)),
        "last_year": (date(today.year - 1, 1, 1), date(today.year, 1, 1)),
        "year_to_date": (date(today.year, 1, 1), today + timedelta(days=1)),
        "last_7_days": (today - timedelta(days=6), today + timedelta(days=1)),
        "last_30_days": (today - timedelta(days=29), today + timedelta(days=1)),
        "last_90_days": (today - timedelta(days=89), today + timedelta(days=1)),
        "last_12_months": (_add_months(month, -12), month),
    }
    return table.get(key)


def parse_period(text: str, today: date) -> Period:
    """Resolve text to a Period. today is the data's reference date."""
    if not text or not str(text).strip():
        raise PeriodError("empty period")
    raw = str(text).strip()
    key = re.sub(r"[\s\-]+", "_", raw.lower())
    if rel := _relative(key, today):
        return Period(raw, *rel)
    if ".." in raw:
        a, b = raw.split("..", 1)
        start, _ = _absolute(a)
        _, end = _absolute(b)
        if end <= start:
            raise PeriodError(f"{raw}: the range ends before it starts")
        return Period(raw, start, end)
    return Period(raw, *_absolute(raw))
