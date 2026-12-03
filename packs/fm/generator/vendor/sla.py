"""
SLA deadline calculation.

Two clocks, as defined in Clause 5.0 of the contracts:
- around the clock: deadline = received + N hours
- business hours:   only Monday to Friday, 08:00 to 17:00 Swiss time count,
                    excluding the public holidays of the canton named in the contract

Overrides: a contract can change the canton's list (Annex B of the contracts). Pass them as
overrides={date: True} for an extra day off, {date: False} for a working day on a legal holiday.
Without overrides the result is the same as before the parameter existed.

All inputs and outputs are timezone-aware. Results are returned in UTC.
"""
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import holidays

SWISS = ZoneInfo("Europe/Zurich")
OPEN = time(8, 0)
CLOSE = time(17, 0)


@lru_cache(maxsize=64)
def _holidays(canton: str, year: int) -> frozenset[date]:
    return frozenset(holidays.Switzerland(subdiv=canton, years=year).keys())


def is_business_day(d: date, canton: str, overrides: Mapping[date, bool] | None = None) -> bool:
    if d.weekday() >= 5:
        return False
    if overrides and d in overrides:
        return not overrides[d]
    return d not in _holidays(canton, d.year)


def _next_opening(d: date) -> datetime:
    return datetime.combine(d + timedelta(days=1), OPEN, tzinfo=SWISS)


def add_business_hours(start: datetime, hours: float, canton: str,
                       overrides: Mapping[date, bool] | None = None) -> datetime:
    """Adds business hours to start. Time outside business hours does not count."""
    if start.tzinfo is None:
        raise ValueError("start must be timezone-aware")
    if hours <= 0:
        raise ValueError("hours must be positive")

    t = start.astimezone(SWISS)
    remaining = timedelta(hours=hours)
    for _ in range(3660):  # safety limit: about 10 years of days
        d = t.date()
        if not is_business_day(d, canton, overrides):
            t = _next_opening(d)
            continue
        opens = datetime.combine(d, OPEN, tzinfo=SWISS)
        closes = datetime.combine(d, CLOSE, tzinfo=SWISS)
        if t < opens:
            t = opens
        if t >= closes:
            t = _next_opening(d)
            continue
        available = closes - t
        if remaining <= available:
            return (t + remaining).astimezone(timezone.utc)
        remaining -= available
        t = _next_opening(d)
    raise RuntimeError("deadline calculation did not finish")


def deadline(start: datetime, hours: float, business_hours_only: bool, canton: str,
             overrides: Mapping[date, bool] | None = None) -> datetime:
    if start.tzinfo is None:
        raise ValueError("start must be timezone-aware")
    if business_hours_only:
        return add_business_hours(start, hours, canton, overrides)
    # Add real elapsed time in UTC. Adding to Swiss local time would count clock time
    # and be one hour off on the nights when daylight saving time starts or ends.
    return start.astimezone(timezone.utc) + timedelta(hours=hours)


def to_swiss(dt: datetime) -> str:
    """Readable local time for humans, e.g. 'Mon 2026-11-23 10:00 (Swiss time)'."""
    return dt.astimezone(SWISS).strftime("%a %Y-%m-%d %H:%M") + " (Swiss time)"