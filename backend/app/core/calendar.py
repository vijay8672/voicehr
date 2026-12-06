"""Calendar helpers shared by validation and the fake HRMS. These are pure functions."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

Clock = Callable[[], dt.datetime]


def ist_now() -> dt.datetime:
    return dt.datetime.now(IST)


def ist_today(clock: Clock = ist_now) -> dt.date:
    return clock().astimezone(IST).date()


def daterange(start: dt.date, end: dt.date) -> Iterable[dt.date]:
    d = start
    while d <= end:
        yield d
        d += dt.timedelta(days=1)


def leave_days(
    start: dt.date,
    end: dt.date,
    *,
    weekly_off_days: Iterable[int],
    holidays: Iterable[dt.date],
    half_day: bool = False,
) -> tuple[float, list[dt.date], list[dt.date]]:
    """Return ``(chargeable_days, working_dates, skipped_dates)``.

    Weekly offs and holidays inside the range are skipped, as most Indian leave policies do
    for casual and sick leave. A half day is always 0.5, and only when it falls on a working day.
    """
    offs = set(weekly_off_days)
    hols = set(holidays)
    working: list[dt.date] = []
    skipped: list[dt.date] = []
    for d in daterange(start, end):
        (skipped if d.weekday() in offs or d in hols else working).append(d)
    if half_day:
        return (0.5 if working else 0.0), working, skipped
    return float(len(working)), working, skipped


def fmt_days(n: float) -> str:
    """Format a day count for speech: 1 → '1 day', 0.5 → 'half a day', 2.5 → '2.5 days'."""
    if n == 0.5:
        return "half a day"
    if n == int(n):
        n_i = int(n)
        return f"{n_i} day" if n_i == 1 else f"{n_i} days"
    return f"{n:g} days"


def spoken_date(d: dt.date) -> str:
    """'Friday, 11 December 2026': unambiguous in every locale, which matters for read-backs."""
    return d.strftime("%A, %d %B %Y").replace(" 0", " ")
