"""Deterministic resolution of spoken dates in Telugu, Hindi, English and code-switched mixes.

The model passes date strings to tools as it heard them, for example ``"repu"``, ``"kal"``,
``"ee shukravaram"``, ``"next Friday"`` or ``"2026-12-11"``. The server resolves them here,
in Asia/Kolkata, so the date that ends up in the HRMS never depends on the LLM's arithmetic.
Every resolution is spoken back as an absolute date before any write.

Conventions (documented in ARCHITECTURE.md):

* ``kal`` / ``कल`` means tomorrow when ``prefer_future`` (leave requests) and yesterday otherwise.
  The result is flagged ``ambiguous`` so the read-back always names the date.
* A bare weekday, or ``this <weekday>`` / ``ee <vaaram>`` / ``is <vaar>``, is the next occurrence
  on or after today.
* ``next <weekday>`` / ``vachhe <vaaram>`` / ``agle <vaar>`` is the first occurrence strictly after
  today. It is flagged ``ambiguous`` when that day falls in the current week, because some speakers
  mean the following week.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

# weekday index (Mon=0) → spellings in English / Hindi (roman + Devanagari) / Telugu (roman + script)
_WEEKDAYS: dict[int, tuple[str, ...]] = {
    0: ("monday", "mon", "somvar", "somwar", "somvaar", "सोमवार", "somavaram", "somavaaram", "సోమవారం"),
    1: ("tuesday", "tue", "tues", "mangalvar", "mangalwar", "मंगलवार", "mangalavaram", "mangalavaaram", "మంగళవారం"),
    2: ("wednesday", "wed", "budhvar", "budhwar", "बुधवार", "budhavaram", "budhavaaram", "బుధవారం"),
    3: ("thursday", "thu", "thur", "thurs", "guruvar", "guruwar", "brihaspativar", "गुरुवार", "बृहस्पतिवार",
        "guruvaram", "guruvaaram", "lakshmivaram", "గురువారం", "లక్ష్మివారం"),
    4: ("friday", "fri", "shukravar", "shukrawar", "sukravar", "शुक्रवार", "shukravaram", "sukravaram",
        "shukravaaram", "శుక్రవారం"),
    5: ("saturday", "sat", "shanivar", "shaniwar", "शनिवार", "shanivaram", "sanivaram", "shanivaaram", "శనివారం"),
    6: ("sunday", "sun", "ravivar", "raviwar", "itvar", "इतवार", "रविवार", "aadivaram", "adivaram",
        "aadivaaram", "ఆదివారం"),
}
_WEEKDAY_LOOKUP = {name: idx for idx, names in _WEEKDAYS.items() for name in names}

_TODAY = ("today", "aaj", "आज", "ivala", "ivvala", "eeroju", "ee roju", "ఈరోజు", "ఈ రోజు", "ఇవాళ")
_TOMORROW = ("tomorrow", "tmrw", "tmr", "repu", "repoddu", "రేపు")
_KAL = ("kal", "कल")
_DAY_AFTER = ("day after tomorrow", "parso", "parson", "parsoon", "परसों", "ellundi", "ఎల్లుండి")
_YESTERDAY = ("yesterday", "ninna", "నిన్న")

_THIS = ("this", "ee", "is", "iss", "ఈ", "इस", "coming", "aane wale", "aanewala", "aane wala")
_NEXT = ("next", "agle", "agla", "agli", "अगले", "vachhe", "vache", "vacche", "vachey", "వచ్చే", "following")


@dataclass(frozen=True)
class DateResolution:
    date: dt.date | None
    matched: str = ""
    ambiguous: bool = False
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.date is not None


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFC", text).strip().lower()
    t = re.sub(r"[,.!?;:\"']", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _has_word(text: str, word: str) -> bool:
    if not word.isascii():
        return word in text
    return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text) is not None


def _upcoming(today: dt.date, weekday: int, *, strictly_after: bool) -> dt.date:
    delta = (weekday - today.weekday()) % 7
    if delta == 0 and strictly_after:
        delta = 7
    return today + dt.timedelta(days=delta)


def resolve_date(expr: str, today: dt.date, *, prefer_future: bool = True) -> DateResolution:
    """Resolve a spoken or ISO date expression relative to ``today`` (which must be IST)."""
    if not expr or not expr.strip():
        return DateResolution(None, note="empty")
    raw = expr.strip()

    # 1) ISO (what Gemini is asked to send when it is sure)
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
    if m:
        try:
            return DateResolution(dt.date(int(m[1]), int(m[2]), int(m[3])), "iso")
        except ValueError:
            return DateResolution(None, note="invalid calendar date")

    t = _norm(raw)

    # 2) dd/mm/yyyy, dd-mm-yyyy, dd/mm (Indian day-first order)
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?", t)
    if m:
        day, month = int(m[1]), int(m[2])
        year = int(m[3]) if m[3] else today.year
        if year < 100:
            year += 2000
        try:
            d = dt.date(year, month, day)
        except ValueError:
            return DateResolution(None, note="invalid calendar date")
        if not m[3] and d < today and prefer_future:
            d = d.replace(year=d.year + 1)
        return DateResolution(d, "numeric")

    # 3) relative day words. Order matters: "day after tomorrow" contains "tomorrow".
    if any(_has_word(t, w) for w in _DAY_AFTER):
        return DateResolution(today + dt.timedelta(days=2), "day_after_tomorrow")
    if any(_has_word(t, w) for w in _TOMORROW):
        return DateResolution(today + dt.timedelta(days=1), "tomorrow")
    if any(_has_word(t, w) for w in _YESTERDAY):
        return DateResolution(today - dt.timedelta(days=1), "yesterday")
    if any(_has_word(t, w) for w in _TODAY):
        return DateResolution(today, "today")
    if any(_has_word(t, w) for w in _KAL):
        if prefer_future:
            return DateResolution(today + dt.timedelta(days=1), "kal", ambiguous=True,
                                  note="'kal' can mean tomorrow or yesterday; assumed tomorrow")
        return DateResolution(today - dt.timedelta(days=1), "kal", ambiguous=True,
                              note="'kal' can mean tomorrow or yesterday; assumed yesterday")

    # 4) "in N days" / "N din baad" / "N rojula tarvata"
    m = re.search(r"(?:in\s+)?(\d{1,2})\s*(?:days?|din|dino|roju|rojulu|rojula)\s*(?:later|baad|bad|tarvata|taruvatha)?", t)
    if m and re.search(r"in\s+\d|baad|bad|later|tarvata|taruvatha", t):
        return DateResolution(today + dt.timedelta(days=int(m[1])), "in_n_days")

    # 5) weekday with optional this/next modifier
    for name, idx in sorted(_WEEKDAY_LOOKUP.items(), key=lambda kv: -len(kv[0])):
        if _has_word(t, name):
            is_next = any(_has_word(t, w) for w in _NEXT)
            is_this = any(_has_word(t, w) for w in _THIS)
            if is_next:
                d = _upcoming(today, idx, strictly_after=True)
                same_week = d.isocalendar()[1] == today.isocalendar()[1] and d.year == today.year
                return DateResolution(
                    d, "next_weekday", ambiguous=same_week,
                    note="'next' could mean the following week" if same_week else "",
                )
            d = _upcoming(today, idx, strictly_after=False)
            return DateResolution(d, "this_weekday" if is_this else "weekday")

    # 6) "11 december", "december 11", "11th dec 2026", "11 tareekh", "11va tedi"
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]+)(?:\s+(\d{4}))?", t)
    m2 = re.search(r"([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(\d{4}))?", t)
    for day_s, mon_s, year_s in ((m[1], m[2], m[3]) if m else (None, None, None),
                                 (m2[2], m2[1], m2[3]) if m2 else (None, None, None)):
        if day_s and mon_s and mon_s in _MONTHS:
            year = int(year_s) if year_s else today.year
            try:
                d = dt.date(year, _MONTHS[mon_s], int(day_s))
            except ValueError:
                return DateResolution(None, note="invalid calendar date")
            if not year_s and d < today and prefer_future:
                d = d.replace(year=year + 1)
            return DateResolution(d, "day_month")
    m = re.fullmatch(
        r"(\d{1,2})(?:st|nd|rd|th|va|vi|va tedi|tedi|tareekh|tarikh|tarik)?(?:\s+(?:tedi|tareekh|tarikh|तारीख|తేదీ))?", t
    )
    if m:
        day = int(m[1])
        y, mo = today.year, today.month
        for _ in range(3):
            try:
                d = dt.date(y, mo, day)
                if d >= today or not prefer_future:
                    return DateResolution(d, "day_of_month", ambiguous=True, note="month assumed")
            except ValueError:
                pass
            mo = 1 if mo == 12 else mo + 1
            y = y + 1 if mo == 1 else y
        return DateResolution(None, note="invalid day of month")

    return DateResolution(None, note="unrecognised date expression")
