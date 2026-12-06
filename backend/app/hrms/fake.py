"""In-memory fake HRMS for MOCK_HRMS=true. It implements :class:`app.hrms.protocol.HRMSClient`.

The fake enforces the same server-side rules the real HRMS does: balance, overlap, blackout,
no self-approval, and approvers acting only on their own reports. That keeps the demo honest
even when staging is down. Relative seed dates are computed from "today" in IST, so the demo
script works on any day.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import secrets
from dataclasses import dataclass, field

from app.core.calendar import Clock, ist_now, ist_today, leave_days
from app.hrms.errors import (
    HRMSAuthError,
    HRMSConflictError,
    HRMSForbiddenError,
    HRMSNotFoundError,
    HRMSValidationError,
)
from app.hrms.models import (
    ApprovalDecisionResult,
    AttendanceResult,
    AttendanceStatus,
    AttendanceWrite,
    BatchValidationResult,
    BlackoutPeriod,
    Holiday,
    LeaveBalance,
    LeaveCreate,
    LeavePolicy,
    LeaveRequest,
    LeaveStatus,
    LeaveType,
    TokenPair,
    UserProfile,
)

FAKE_PASSWORD = "demo"  # MOCK mode only. This fake never runs against real data.


@dataclass
class _Employee:
    id: str
    username: str
    name: str
    role: str
    manager_id: str | None
    preferred_language: str


@dataclass
class _Balance:
    total: float
    used: float = 0.0
    pending: float = 0.0
    eligible: bool = True
    ineligible_reason: str | None = None

    @property
    def available(self) -> float:
        return self.total - self.used - self.pending


@dataclass
class _Attendance:
    check_in: dt.datetime | None = None
    check_out: dt.datetime | None = None
    writes: list[dict[str, object]] = field(default_factory=list)


def _next_weekday(d: dt.date, weekday: int) -> dt.date:
    """Next occurrence of ``weekday`` strictly after ``d``."""
    return d + dt.timedelta(days=((weekday - d.weekday() - 1) % 7) + 1)


class FakeHRMS:
    """Deterministic, async, concurrency-safe fake. Write operations are idempotent per key."""

    LEAVE_TYPES = (
        LeaveType(id="lt_cl", name="Casual Leave", code="CL", allow_half_day=True),
        LeaveType(id="lt_sl", name="Sick Leave", code="SL", allow_half_day=True),
        LeaveType(id="lt_el", name="Earned Leave", code="EL", allow_half_day=False),
    )

    def __init__(self, clock: Clock = ist_now) -> None:
        self._clock = clock
        self._lock = asyncio.Lock()
        self._tokens: dict[str, str] = {}
        self._seed()

    async def reset(self) -> None:
        """Back to the seed data for a fresh demo take. Signed-in sessions stay valid."""
        async with self._lock:
            self._seed()

    def _seed(self) -> None:
        self._idem: dict[str, object] = {}
        self._ids = itertools.count(5001)
        today = ist_today(self._clock)

        self.employees: dict[str, _Employee] = {
            e.id: e
            for e in (
                _Employee("E1001", "priya", "Priya Reddy", "employee", "M2001", "te-IN"),
                _Employee("E1002", "ravi", "Ravi Kumar", "employee", "M2001", "hi-IN"),
                _Employee("E1003", "suresh", "Suresh Yadav", "employee", "M2001", "hi-IN"),
                _Employee("M2001", "anil", "Anil Sharma", "manager", None, "en-IN"),
            )
        }
        self.balances: dict[str, dict[str, _Balance]] = {
            "E1001": {"lt_cl": _Balance(8, used=2), "lt_sl": _Balance(6, used=2), "lt_el": _Balance(12, used=2)},
            "E1002": {"lt_cl": _Balance(8, used=7.5), "lt_sl": _Balance(6, used=4), "lt_el": _Balance(12, used=9)},
            "E1003": {
                "lt_cl": _Balance(8, used=5), "lt_sl": _Balance(6, used=1),
                "lt_el": _Balance(0, eligible=False, ineligible_reason="Earned Leave starts after probation"),
            },
            "M2001": {"lt_cl": _Balance(8), "lt_sl": _Balance(6), "lt_el": _Balance(15)},
        }

        # The blackout is the Mon–Wed of the week after next ("quarterly stock audit").
        audit_start = _next_weekday(today, 0) + dt.timedelta(days=7)
        self.policy = LeavePolicy(
            weekly_off_days=[6],  # Sunday: six-day shop-floor week
            leave_year_basis="calendar",
            blackout_periods=[
                BlackoutPeriod(
                    start_date=audit_start, end_date=audit_start + dt.timedelta(days=2),
                    reason="Quarterly stock audit: all hands on the floor",
                )
            ],
            allow_past_dates=True,
            max_backdate_days=3,  # sick leave can be filed for the last 3 days
            effective_from=dt.date(today.year, 1, 1),
            policy_text=(
                "Casual Leave: 8 days/year, half days allowed, apply at least 1 day in advance except emergencies. "
                "Sick Leave: 6 days/year, can be applied up to 3 days after the absence; medical certificate needed "
                "for more than 2 consecutive days. Earned Leave: 12 days/year after probation, full days only, "
                "apply 7 days in advance. Sundays and declared holidays inside a leave range are not counted. "
                "No leave during declared blackout periods such as the quarterly stock audit; HR can grant "
                "exceptions for emergencies."
            ),
        )
        self.holidays: list[Holiday] = [
            Holiday(date=dt.date(2026, 12, 25), name="Christmas"),
            Holiday(date=dt.date(2027, 1, 1), name="New Year's Day"),
            Holiday(date=dt.date(2027, 1, 14), name="Makar Sankranti / Pongal"),
            Holiday(date=dt.date(2027, 1, 26), name="Republic Day"),
        ]
        self.requests: dict[str, LeaveRequest] = {}
        self.attendance: dict[str, _Attendance] = {e: _Attendance() for e in self.employees}

        # Seed: Suresh already has a pending request, so the manager queue is not empty.
        thu = _next_weekday(today, 3)
        self._insert_request("E1003", "lt_cl", thu, thu, reason="Family function in village")
        # Seed: Priya has an approved leave next-next Friday (used in the overlap demo).
        fri = _next_weekday(today, 4) + dt.timedelta(days=7)
        r = self._insert_request("E1001", "lt_cl", fri, fri, reason="Bank work")
        self._decide(r.id, LeaveStatus.APPROVED)

    # ---------------------------------------------------------------- helpers
    @property
    def supports_cancel(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None

    def _who(self, token: str) -> _Employee:
        emp_id = self._tokens.get(token)
        if emp_id is None:
            raise HRMSAuthError("Session expired. Please log in again.")
        return self.employees[emp_id]

    def _type(self, leave_type_id: str) -> LeaveType:
        for t in self.LEAVE_TYPES:
            if t.id == leave_type_id:
                return t
        raise HRMSValidationError("Unknown leave type", code="INVALID_LEAVE_TYPE")

    def _holiday_dates(self) -> list[dt.date]:
        return [h.date for h in self.holidays]

    def _insert_request(
        self, emp_id: str, lt_id: str, start: dt.date, end: dt.date, *, reason: str | None,
        half_day: bool = False, half_day_period: str | None = None,
    ) -> LeaveRequest:
        days, _, _ = leave_days(start, end, weekly_off_days=self.policy.weekly_off_days,
                                holidays=self._holiday_dates(), half_day=half_day)
        lt = self._type(lt_id)
        req = LeaveRequest(
            id=f"LR{next(self._ids)}", employee_id=emp_id, employee_name=self.employees[emp_id].name,
            leave_type_id=lt_id, leave_type_name=lt.name, start_date=start, end_date=end, days=days,
            status=LeaveStatus.PENDING.value, is_half_day=half_day, half_day_period=half_day_period,
            reason=reason, created_at=self._clock(),
        )
        self.requests[req.id] = req
        self.balances[emp_id][lt_id].pending += days
        return req

    def _decide(self, req_id: str, status: LeaveStatus, rejection_reason: str | None = None) -> LeaveRequest:
        req = self.requests[req_id]
        bal = self.balances[req.employee_id or ""][req.leave_type_id or ""]
        days = req.days or 0
        bal.pending -= days
        if status == LeaveStatus.APPROVED:
            bal.used += days
        req.status = status.value
        if rejection_reason:
            req.rejection_reason = rejection_reason
        return req

    def _replay(self, key: str) -> object | None:
        return self._idem.get(key)

    # ------------------------------------------------------------------- auth
    async def login(self, username: str, password: str) -> TokenPair:
        uname = username.strip().lower().split("@")[0]
        emp = next((e for e in self.employees.values() if e.username == uname), None)
        if emp is None or not secrets.compare_digest(password, FAKE_PASSWORD):
            raise HRMSAuthError("Incorrect email or password")
        token = f"fake.{secrets.token_urlsafe(24)}"
        self._tokens[token] = emp.id
        return TokenPair(access_token=token, refresh_token=None, token_type="bearer", expires_in=8 * 3600)  # noqa: S106

    async def refresh(self, refresh_token: str) -> TokenPair:
        raise HRMSAuthError("The demo HRMS does not issue refresh tokens")

    async def get_profile(self, token: str) -> UserProfile:
        e = self._who(token)
        return UserProfile(
            employee_id=e.id, name=e.name, email=f"{e.username}@demo.ziantrix.invalid", role=e.role,
            is_manager=e.role == "manager", tenant_id="demo", preferred_language=e.preferred_language,
        )

    # ------------------------------------------------------------- attendance
    async def get_attendance_status(self, token: str) -> AttendanceStatus:
        e = self._who(token)
        a = self.attendance[e.id]
        today = ist_today(self._clock)
        ci = a.check_in if a.check_in and a.check_in.date() == today else None
        co = a.check_out if a.check_out and a.check_out.date() == today else None
        is_in = ci is not None and co is None
        worked = None
        if ci:
            worked = round(((co or self._clock()) - ci).total_seconds() / 3600, 2)
        return AttendanceStatus(
            is_checked_in=is_in, check_in_time=ci, check_out_time=co,
            session_state="CHECKED_IN" if is_in else ("CHECKED_OUT" if co else "NOT_STARTED"),
            shift={"name": "General shift", "start": "09:00", "end": "18:00"}, hours_worked=worked,
        )

    async def check_in(self, token: str, body: AttendanceWrite, *, idempotency_key: str) -> AttendanceResult:
        async with self._lock:
            if (prev := self._replay(idempotency_key)) is not None:
                return prev  # type: ignore[return-value]
            e = self._who(token)
            status = await self.get_attendance_status(token)
            if status.is_checked_in:
                raise HRMSConflictError("You are already checked in", code="ALREADY_CHECKED_IN")
            a = self.attendance[e.id]
            a.check_in, a.check_out = self._clock(), None
            a.writes.append(body.model_dump(exclude_none=True))
            res = AttendanceResult(id=f"AT{next(self._ids)}", status="CHECKED_IN", check_in_time=a.check_in)
            self._idem[idempotency_key] = res
            return res

    async def check_out(self, token: str, body: AttendanceWrite, *, idempotency_key: str) -> AttendanceResult:
        async with self._lock:
            if (prev := self._replay(idempotency_key)) is not None:
                return prev  # type: ignore[return-value]
            e = self._who(token)
            status = await self.get_attendance_status(token)
            if not status.is_checked_in:
                raise HRMSConflictError("You have not checked in today", code="NOT_CHECKED_IN")
            a = self.attendance[e.id]
            a.check_out = self._clock()
            a.writes.append(body.model_dump(exclude_none=True))
            res = AttendanceResult(id=f"AT{next(self._ids)}", status="CHECKED_OUT", check_out_time=a.check_out)
            self._idem[idempotency_key] = res
            return res

    # ------------------------------------------------------------------ leave
    async def list_leave_types(self, token: str) -> list[LeaveType]:
        self._who(token)
        return [t.model_copy() for t in self.LEAVE_TYPES]

    async def get_leave_balances(self, token: str, *, include_ineligible: bool = True) -> list[LeaveBalance]:
        e = self._who(token)
        out = []
        for t in self.LEAVE_TYPES:
            b = self.balances[e.id][t.id]
            if not b.eligible and not include_ineligible:
                continue
            out.append(LeaveBalance(
                leave_type_id=t.id, leave_type_name=t.name, code=t.code, available=b.available, used=b.used,
                pending=b.pending, total=b.total, eligible=b.eligible, ineligible_reason=b.ineligible_reason,
            ))
        return out

    async def get_leave_policy(self, token: str) -> LeavePolicy:
        self._who(token)
        return self.policy.model_copy(update={"holidays": list(self.holidays)})

    async def list_holidays(self, token: str, year: int) -> list[Holiday]:
        self._who(token)
        return [h for h in self.holidays if h.date.year == year]

    async def list_my_leave_requests(self, token: str, *, since: dt.date | None = None) -> list[LeaveRequest]:
        e = self._who(token)
        return [
            r.model_copy() for r in self.requests.values()
            if r.employee_id == e.id and (since is None or r.end_date >= since)
        ]

    async def validate_leave(self, token: str, body: LeaveCreate) -> BatchValidationResult | None:
        self._who(token)
        return None  # Mirrors an HRMS without a preview endpoint; local validation covers it.

    async def create_leave_request(self, token: str, body: LeaveCreate, *, idempotency_key: str) -> LeaveRequest:
        async with self._lock:
            if (prev := self._replay(idempotency_key)) is not None:
                return prev  # type: ignore[return-value]
            e = self._who(token)
            lt = self._type(body.leave_type_id)
            bal = self.balances[e.id][lt.id]
            if body.end_date < body.start_date:
                raise HRMSValidationError("End date is before start date", code="INVALID_RANGE")
            if not bal.eligible:
                raise HRMSValidationError(bal.ineligible_reason or "Not eligible", code="NOT_ELIGIBLE")
            if body.is_half_day and not lt.allow_half_day:
                raise HRMSValidationError(f"{lt.name} cannot be taken as a half day", code="HALF_DAY_NOT_ALLOWED")
            for bp in self.policy.blackout_periods:
                if bp.start_date <= body.end_date and body.start_date <= bp.end_date:
                    raise HRMSValidationError(f"Blackout period: {bp.reason}", code="BLACKOUT_PERIOD")
            for r in self.requests.values():
                if r.employee_id == e.id and r.is_active and r.overlaps(body.start_date, body.end_date):
                    raise HRMSConflictError("Overlaps an existing leave request", code="OVERLAPPING_REQUEST")
            days, _, _ = leave_days(body.start_date, body.end_date, weekly_off_days=self.policy.weekly_off_days,
                                    holidays=self._holiday_dates(), half_day=bool(body.is_half_day))
            if days <= 0:
                raise HRMSValidationError("No working days in the selected range", code="NO_WORKING_DAYS")
            if days > bal.available:
                raise HRMSValidationError("Insufficient leave balance", code="INSUFFICIENT_BALANCE")
            req = self._insert_request(
                e.id, lt.id, body.start_date, body.end_date, reason=body.reason, half_day=bool(body.is_half_day),
                half_day_period=body.half_day_period.value if body.half_day_period else None,
            )
            self._idem[idempotency_key] = req.model_copy()
            return req.model_copy()

    async def cancel_leave_request(self, token: str, request_id: str, *, idempotency_key: str) -> LeaveRequest:
        async with self._lock:
            if (prev := self._replay(idempotency_key)) is not None:
                return prev  # type: ignore[return-value]
            e = self._who(token)
            req = self.requests.get(request_id)
            if req is None or req.employee_id != e.id:
                raise HRMSNotFoundError("Leave request not found")
            if req.status != LeaveStatus.PENDING:
                raise HRMSConflictError(f"Request is already {req.status.lower()}", code="NOT_PENDING")
            self._decide(request_id, LeaveStatus.CANCELLED)
            self._idem[idempotency_key] = req.model_copy()
            return req.model_copy()

    # -------------------------------------------------------------- approvals
    async def list_pending_approvals(self, token: str) -> list[LeaveRequest]:
        e = self._who(token)
        if e.role != "manager":
            raise HRMSForbiddenError("Only approvers can view approvals")
        reports = {x.id for x in self.employees.values() if x.manager_id == e.id}
        return sorted(
            (r.model_copy() for r in self.requests.values()
             if r.status == LeaveStatus.PENDING and r.employee_id in reports),
            key=lambda r: (r.start_date, r.id),
        )

    async def _decide_as(self, token: str, request_id: str, status: LeaveStatus, key: str,
                         reason: str | None = None) -> ApprovalDecisionResult:
        async with self._lock:
            if (prev := self._replay(key)) is not None:
                return prev  # type: ignore[return-value]
            e = self._who(token)
            req = self.requests.get(request_id)
            if req is None:
                raise HRMSNotFoundError("Leave request not found")
            if req.employee_id == e.id:
                raise HRMSForbiddenError("You cannot approve your own leave", code="SELF_APPROVAL")
            if self.employees[req.employee_id or ""].manager_id != e.id:
                raise HRMSForbiddenError("You are not the approver for this request")
            if req.status != LeaveStatus.PENDING:
                raise HRMSConflictError(f"Request is already {req.status.lower()}", code="NOT_PENDING")
            self._decide(request_id, status, reason)
            res = ApprovalDecisionResult(id=request_id, status=status.value)
            self._idem[key] = res
            return res

    async def approve_leave(self, token: str, request_id: str, *, notes: str | None,
                            idempotency_key: str) -> ApprovalDecisionResult:
        return await self._decide_as(token, request_id, LeaveStatus.APPROVED, idempotency_key)

    async def reject_leave(self, token: str, request_id: str, *, rejection_reason: str,
                           idempotency_key: str) -> ApprovalDecisionResult:
        if not rejection_reason.strip():
            raise HRMSValidationError("rejection_reason is required", code="REASON_REQUIRED")
        return await self._decide_as(token, request_id, LeaveStatus.REJECTED, idempotency_key, rejection_reason)
