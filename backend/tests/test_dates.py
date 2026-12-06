import datetime as dt

import pytest

from app.agent.dates import resolve_date
from app.core.calendar import leave_days, spoken_date

THU = dt.date(2026, 12, 3)  # Thursday


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("2026-12-11", dt.date(2026, 12, 11)),
        ("today", THU), ("aaj", THU), ("ఈరోజు", THU), ("ivala", THU), ("आज", THU),
        ("tomorrow", dt.date(2026, 12, 4)), ("repu", dt.date(2026, 12, 4)), ("రేపు", dt.date(2026, 12, 4)),
        ("kal", dt.date(2026, 12, 4)), ("कल", dt.date(2026, 12, 4)),
        ("parso", dt.date(2026, 12, 5)), ("परसों", dt.date(2026, 12, 5)), ("ellundi", dt.date(2026, 12, 5)),
        ("day after tomorrow", dt.date(2026, 12, 5)),
        ("this Friday", dt.date(2026, 12, 4)), ("ee shukravaram", dt.date(2026, 12, 4)),
        ("ee Shukravaram", dt.date(2026, 12, 4)), ("is shukravar", dt.date(2026, 12, 4)),
        ("శుక్రవారం", dt.date(2026, 12, 4)), ("शुक्रवार", dt.date(2026, 12, 4)),
        ("monday", dt.date(2026, 12, 7)), ("somvar", dt.date(2026, 12, 7)), ("somavaram", dt.date(2026, 12, 7)),
        ("thursday", THU),  # bare weekday = on or after today
        ("next thursday", dt.date(2026, 12, 10)), ("agle guruvar", dt.date(2026, 12, 10)),
        ("vachhe guruvaram", dt.date(2026, 12, 10)),
        ("11/12/2026", dt.date(2026, 12, 11)), ("11-12", dt.date(2026, 12, 11)),
        ("11 December", dt.date(2026, 12, 11)), ("december 11th", dt.date(2026, 12, 11)),
        ("2 january", dt.date(2027, 1, 2)),  # past in this year → next year
        ("in 3 days", dt.date(2026, 12, 6)), ("3 din baad", dt.date(2026, 12, 6)),
        ("15 tareekh", dt.date(2026, 12, 15)),
    ],
)
def test_resolves_multilingual_relative_dates(expr: str, expected: dt.date) -> None:
    r = resolve_date(expr, THU)
    assert r.ok, (expr, r.note)
    assert r.date == expected, expr


def test_kal_is_flagged_ambiguous_and_flips_without_future_preference() -> None:
    fut = resolve_date("kal", THU, prefer_future=True)
    past = resolve_date("kal", THU, prefer_future=False)
    assert fut.ambiguous and fut.date == dt.date(2026, 12, 4)
    assert past.date == dt.date(2026, 12, 2)


def test_next_weekday_same_week_is_ambiguous() -> None:
    r = resolve_date("next friday", THU)
    assert r.date == dt.date(2026, 12, 4) and r.ambiguous


def test_yesterday_and_invalid() -> None:
    assert resolve_date("ninna", THU).date == dt.date(2026, 12, 2)
    assert not resolve_date("whenever possible", THU).ok
    assert not resolve_date("2026-02-30", THU).ok
    assert not resolve_date("", THU).ok


def test_leave_days_skip_weekly_off_and_holidays() -> None:
    # Thu 24 Dec → Mon 28 Dec 2026: 25th holiday, 27th Sunday
    days, _working, skipped = leave_days(dt.date(2026, 12, 24), dt.date(2026, 12, 28), weekly_off_days=[6],
                                        holidays=[dt.date(2026, 12, 25)])
    assert days == 3.0
    assert dt.date(2026, 12, 25) in skipped and dt.date(2026, 12, 27) in skipped
    assert leave_days(THU, THU, weekly_off_days=[6], holidays=[], half_day=True)[0] == 0.5
    assert leave_days(dt.date(2026, 12, 6), dt.date(2026, 12, 6), weekly_off_days=[6], holidays=[])[0] == 0


def test_spoken_date_format() -> None:
    assert spoken_date(dt.date(2026, 12, 4)) == "Friday, 4 December 2026"
