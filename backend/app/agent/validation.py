"""Deterministic leave validation, which runs inside ``prepare_leave_request`` *before* any read-back.

No LLM is involved. The model passes what it heard, and this module decides:

* ``ok`` → a pending action is created and the read-back is spoken.
* ``needs_clarification`` → the agent asks one short question (missing type, unclear date, ...).
* ``out_of_policy`` → the agent explains why in one sentence and offers ``alternatives``.

The reason codes are machine-readable and are shown on the UI timeline.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.dates import resolve_date
from app.core.calendar import daterange, fmt_days, leave_days, spoken_date
from app.hrms.models import (
    HalfDayPeriod,
    LeaveBalance,
    LeaveCreate,
    LeavePolicy,
    LeaveRequest,
    LeaveType,
)

MAX_RANGE_DAYS = 31


class Verdict(StrEnum):
    OK = "ok"
    NEEDS_CLARIFICATION = "needs_clarification"
    OUT_OF_POLICY = "out_of_policy"


class LeaveArgs(BaseModel):
    """Arguments of ``prepare_leave_request``, exactly as the model sends them."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    leave_type: str | None = Field(default=None, max_length=60)
    start_date: str | None = Field(default=None, max_length=60)
    end_date: str | None = Field(default=None, max_length=60)
    num_days: int | None = Field(default=None, ge=1, le=MAX_RANGE_DAYS)
    half_day: bool = False
    half_day_period: Literal["first_half", "second_half", "FIRST_HALF", "SECOND_HALF"] | None = None
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("half_day_period", mode="before")
    @classmethod
    def _norm_period(cls, v: Any) -> Any:
        if isinstance(v, str):
            s = v.strip().lower().replace(" ", "_").replace("-", "_")
            if s in ("morning", "first", "1st_half", "pehla", "modati"):
                return "first_half"
            if s in ("afternoon", "evening", "second", "2nd_half", "doosra", "rendava"):
                return "second_half"
            return s
        return v


@dataclass
class LeaveValidation:
    verdict: Verdict
    reasons: list[str] = field(default_factory=list)
    message: str = ""
    readback: str = ""
    alternatives: list[str] = field(default_factory=list)
    leave_type: LeaveType | None = None
    start: dt.date | None = None
    end: dt.date | None = None
    days: float = 0.0
    remaining_after: float | None = None
    skipped: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    body: LeaveCreate | None = None
    options: list[str] = field(default_factory=list)

    def to_tool_result(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.verdict.value, "reason_codes": self.reasons, "message": self.message}
        if self.alternatives:
            out["alternatives"] = self.alternatives
        if self.options:
            out["options"] = self.options
        if self.assumptions:
            out["assumptions"] = self.assumptions
        if self.verdict == Verdict.OK:
            out.update(readback=self.readback, days=self.days, remaining_after=self.remaining_after)
        return out


_TYPE_ALIASES: dict[str, tuple[str, ...]] = {
    "CL": ("casual", "cl", "personal", "aakasmik", "aakasmika", "casual leave", "కాజువల్", "कैजुअल"),
    "SL": ("sick", "sl", "medical", "bimar", "bimari", "bimaari", "bukhar", "fever", "health", "anarogyam",
           "jwaram", "jvaram", "illness", "sick leave", "బీమార్", "జ్వరం", "బీమారి", "बीमार", "बीमारी", "बुखार"),
    "EL": ("earned", "el", "privilege", "pl", "annual", "vacation", "earned leave", "अर्जित"),
}


def match_leave_type(spoken: str | None, types: list[LeaveType]) -> tuple[LeaveType | None, list[LeaveType]]:
    """Match a spoken leave type to the tenant's types. Returns ``(match, candidates_if_ambiguous)``."""
    if not spoken:
        return None, []
    s = spoken.strip().lower()
    for t in types:
        if s in (t.id.lower(), t.name.lower(), (t.code or "").lower()):
            return t, []
    hits: list[LeaveType] = []
    for t in types:
        code = (t.code or "").upper()
        aliases = _TYPE_ALIASES.get(code, ())
        name_words = set(re.findall(r"\w+", t.name.lower())) - {"leave"}
        if any(re.search(rf"(?<!\w){re.escape(a)}(?!\w)", s) for a in aliases) or (
            name_words & set(re.findall(r"\w+", s))
        ):
            hits.append(t)
    if len(hits) == 1:
        return hits[0], []
    return None, hits


def _balance_for(balances: list[LeaveBalance], lt: LeaveType) -> LeaveBalance | None:
    for b in balances:
        if b.leave_type_id == lt.id or (lt.code and b.code == lt.code) or b.leave_type_name.lower() == lt.name.lower():
            return b
    return None


def validate_leave(
    args: LeaveArgs,
    *,
    today: dt.date,
    types: list[LeaveType],
    balances: list[LeaveBalance],
    policy: LeavePolicy,
    holidays: list[dt.date],
    existing: list[LeaveRequest],
) -> LeaveValidation:
    """Pure validation. The caller fetches the HRMS data (and the server preview, if any)."""
    active_types = [t for t in types if t.is_active]
    type_names = [t.name for t in active_types]
    assumptions: list[str] = []

    # 1. Leave type
    lt, candidates = match_leave_type(args.leave_type, active_types)
    if lt is None:
        opts = [c.name for c in candidates] or type_names
        code = "LEAVE_TYPE_AMBIGUOUS" if candidates else (
            "LEAVE_TYPE_REQUIRED" if not args.leave_type else "LEAVE_TYPE_UNKNOWN")
        return LeaveValidation(Verdict.NEEDS_CLARIFICATION, [code],
                               message="Which leave type? Options: " + ", ".join(opts), options=opts)

    # 2. Dates
    if not args.start_date:
        return LeaveValidation(Verdict.NEEDS_CLARIFICATION, ["DATE_REQUIRED"], message="Which date?", leave_type=lt)
    rs = resolve_date(args.start_date, today, prefer_future=True)
    if not rs.ok or rs.date is None:
        return LeaveValidation(Verdict.NEEDS_CLARIFICATION, ["DATE_UNCLEAR"],
                               message=f"I could not understand the date '{args.start_date}'. Ask for the date.",
                               leave_type=lt)
    start = rs.date
    if rs.ambiguous and rs.note:
        assumptions.append(rs.note)
    if args.end_date:
        re_ = resolve_date(args.end_date, start, prefer_future=True)
        if not re_.ok or re_.date is None:
            return LeaveValidation(Verdict.NEEDS_CLARIFICATION, ["DATE_UNCLEAR"],
                                   message=f"I could not understand the end date '{args.end_date}'.", leave_type=lt)
        end = re_.date
    elif args.num_days and args.num_days > 1:
        end = start
        counted = 0
        for d in daterange(start, start + dt.timedelta(days=MAX_RANGE_DAYS * 2)):
            if d.weekday() not in policy.weekly_off_days and d not in holidays:
                counted += 1
            end = d
            if counted == args.num_days:
                break
        assumptions.append(f"{args.num_days} working days counted from {spoken_date(start)}")
    else:
        end = start

    if end < start:
        return LeaveValidation(Verdict.NEEDS_CLARIFICATION, ["INVALID_RANGE"],
                               message="The end date is before the start date. Ask for the correct dates.",
                               leave_type=lt, start=start, end=end)
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        return LeaveValidation(Verdict.OUT_OF_POLICY, ["RANGE_TOO_LONG"],
                               message=f"A single voice request can cover at most {MAX_RANGE_DAYS} days.",
                               alternatives=["split into shorter requests", "escalate to HR"], leave_type=lt)

    # 3. Past dates
    if start < today:
        backdate_ok = policy.allow_past_dates and (today - start).days <= policy.max_backdate_days and (
            (lt.code or "").upper() == "SL" or "sick" in lt.name.lower()
        )
        if not backdate_ok:
            return LeaveValidation(
                Verdict.OUT_OF_POLICY, ["PAST_DATE"],
                message=f"{spoken_date(start)} is in the past. Only sick leave can be filed up to "
                        f"{policy.max_backdate_days} days late.",
                alternatives=["choose a future date", "escalate to HR for a regularisation"],
                leave_type=lt, start=start, end=end,
            )

    # 4. Half day rules
    period: HalfDayPeriod | None = None
    if args.half_day:
        if start != end:
            return LeaveValidation(Verdict.NEEDS_CLARIFICATION, ["HALF_DAY_SINGLE_DATE"],
                                   message="A half day must be a single date. Which date?", leave_type=lt)
        if not lt.allow_half_day:
            others = [t.name for t in active_types if t.allow_half_day and t.id != lt.id]
            return LeaveValidation(Verdict.OUT_OF_POLICY, ["HALF_DAY_NOT_ALLOWED"],
                                   message=f"{lt.name} cannot be taken as a half day.",
                                   alternatives=[f"half day of {n}" for n in others] + [f"full day of {lt.name}"],
                                   leave_type=lt)
        if not args.half_day_period:
            return LeaveValidation(Verdict.NEEDS_CLARIFICATION, ["HALF_DAY_PERIOD_REQUIRED"],
                                   message="First half (morning) or second half (afternoon)?",
                                   options=["first half", "second half"], leave_type=lt)
        period = HalfDayPeriod(args.half_day_period.upper())

    # 5. Eligibility and balance record
    bal = _balance_for(balances, lt)
    if bal is None or not bal.eligible:
        why = (bal.ineligible_reason if bal else None) or f"You are not eligible for {lt.name}."
        alts = [f"{b.leave_type_name} ({b.available:g} left)" for b in balances if b.eligible and b.available > 0]
        return LeaveValidation(Verdict.OUT_OF_POLICY, ["NOT_ELIGIBLE"], message=why,
                               alternatives=[*alts, "escalate to HR"], leave_type=lt)

    # 6. Blackout periods
    for bp in policy.blackout_periods:
        if bp.start_date <= end and start <= bp.end_date:
            next_ok = bp.end_date + dt.timedelta(days=1)
            while next_ok.weekday() in policy.weekly_off_days or next_ok in holidays:
                next_ok += dt.timedelta(days=1)
            return LeaveValidation(
                Verdict.OUT_OF_POLICY, ["BLACKOUT_PERIOD"],
                message=f"Leave is blocked from {spoken_date(bp.start_date)} to {spoken_date(bp.end_date)}"
                        f" ({bp.reason or 'blackout period'}).",
                alternatives=[f"apply from {spoken_date(next_ok)}", "escalate to HR for an emergency exception"],
                leave_type=lt, start=start, end=end,
            )

    # 7. Working days, weekly offs, holidays
    days, _working, skipped = leave_days(start, end, weekly_off_days=policy.weekly_off_days,
                                        holidays=holidays, half_day=args.half_day)
    hol_names = {h: h for h in holidays}
    skipped_txt = [spoken_date(d) + (" (holiday)" if d in hol_names else " (weekly off)") for d in skipped]
    if days <= 0:
        return LeaveValidation(Verdict.OUT_OF_POLICY, ["NO_WORKING_DAYS"],
                               message="Those dates are weekly offs or holidays, so no leave is needed.",
                               leave_type=lt, start=start, end=end, skipped=skipped_txt)

    # 8. Overlap / duplicate with existing active requests
    for r in existing:
        if r.is_active and r.overlaps(start, end):
            same = r.start_date == start and r.end_date == end and (r.leave_type_id == lt.id)
            code = "DUPLICATE_REQUEST" if same else "OVERLAPPING_REQUEST"
            when = spoken_date(r.start_date) if r.start_date == r.end_date else \
                f"{spoken_date(r.start_date)} to {spoken_date(r.end_date)}"
            return LeaveValidation(
                Verdict.OUT_OF_POLICY, [code],
                message=f"You already have {r.leave_type_name or 'a leave'} {r.status.lower()} for {when} "
                        f"(request {r.id}).",
                alternatives=["choose different dates"] + (["withdraw the existing request first"]
                                                           if r.status == "PENDING" else []),
                leave_type=lt, start=start, end=end,
            )

    # 9. Balance
    if days > bal.available:
        alts = []
        if bal.available >= 0.5 and lt.allow_half_day and days > 0.5:
            alts.append(f"half day of {lt.name}")
        if bal.available >= 1 and days > 1:
            alts.append(f"{fmt_days(float(int(bal.available)))} of {lt.name} instead")
        for b in balances:
            if b.leave_type_id != bal.leave_type_id and b.eligible and b.available >= days:
                alts.append(f"{b.leave_type_name} ({b.available:g} days left)")
        alts.append("escalate to HR (e.g. leave without pay)")
        return LeaveValidation(
            Verdict.OUT_OF_POLICY, ["INSUFFICIENT_BALANCE"],
            message=f"You need {fmt_days(days)} but have only {fmt_days(bal.available) if bal.available else '0 days'}"
                    f" of {lt.name} left.",
            alternatives=alts, leave_type=lt, start=start, end=end, days=days,
        )

    remaining = round(bal.available - days, 2)
    if days == 0.5:
        when = f"half a day ({'morning' if period == HalfDayPeriod.FIRST_HALF else 'afternoon'}) on {spoken_date(start)}"
    elif start == end:
        when = f"1 day on {spoken_date(start)}"
    else:
        when = f"{fmt_days(days)} from {spoken_date(start)} to {spoken_date(end)}"
    skip_note = f" ({', '.join(skipped_txt)} not counted)" if skipped_txt else ""
    readback = (f"{lt.name}, {when}{skip_note}. You will have {remaining:g} {lt.name} left. "
                f"Shall I go ahead?")
    body = LeaveCreate(
        leave_type_id=lt.id, start_date=start, end_date=end, reason=args.reason or None,
        is_half_day=True if args.half_day else None, half_day_period=period,
    )
    return LeaveValidation(
        Verdict.OK, [], message="Valid. Speak the read-back exactly and wait for a yes.", readback=readback,
        leave_type=lt, start=start, end=end, days=days, remaining_after=remaining,
        skipped=skipped_txt, assumptions=assumptions, body=body,
    )
