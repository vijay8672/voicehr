"""Typed models for the Ziantrix HRMS public API.

The HRMS returns a mix of snake_case and camelCase keys, for example
``/attendance/current-status`` returns ``isCheckedIn``. Every inbound model therefore:

* accepts both spellings (``populate_by_name`` plus explicit aliases), and
* keeps unknown fields (``extra="allow"``), so a new HRMS field never breaks a voice turn.

``scripts/sync_openapi.py`` downloads the authenticated ``/openapi.json``.
``tests/test_contract_openapi.py`` then checks every path and field used here against it.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class _In(BaseModel):
    """Base for models parsed from HRMS responses: tolerant and alias-aware."""

    model_config = ConfigDict(populate_by_name=True, extra="allow", str_strip_whitespace=True)


class _Out(BaseModel):
    """Base for request bodies we send: strict and exact."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------- auth
class TokenPair(_In):
    access_token: str = Field(validation_alias=AliasChoices("access_token", "accessToken", "token"))
    refresh_token: str | None = Field(
        default=None, validation_alias=AliasChoices("refresh_token", "refreshToken")
    )
    token_type: str = Field(default="bearer", validation_alias=AliasChoices("token_type", "tokenType"))
    expires_in: int | None = Field(default=None, validation_alias=AliasChoices("expires_in", "expiresIn"))

    def __repr__(self) -> str:  # never leak tokens through repr/logs
        return "TokenPair(<redacted>)"

    __str__ = __repr__


class UserProfile(_In):
    employee_id: str = Field(validation_alias=AliasChoices("employee_id", "employeeId", "id", "sub"))
    name: str = Field(default="", validation_alias=AliasChoices("name", "full_name", "fullName", "display_name"))
    email: str | None = None
    role: str = Field(default="employee", validation_alias=AliasChoices("role", "user_role", "userRole"))
    is_manager: bool = Field(default=False, validation_alias=AliasChoices("is_manager", "isManager"))
    tenant_id: str | None = Field(default=None, validation_alias=AliasChoices("tenant_id", "tenantId"))
    preferred_language: str | None = None

    @field_validator("employee_id", mode="before")
    @classmethod
    def _id_to_str(cls, v: Any) -> str:
        return str(v)

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name else ""


# ---------------------------------------------------------------------- attendance
class AttendanceWrite(_Out):
    location: str | None = None
    coordinates: str | None = Field(default=None, pattern=r"^-?\d{1,2}(\.\d+)?,-?\d{1,3}(\.\d+)?$")
    accuracy_m: float | None = Field(default=None, ge=0, le=100000)
    is_mocked: bool | None = None
    source: str | None = Field(default=None, max_length=40)
    device_info: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=500)


class AttendanceStatus(_In):
    is_checked_in: bool = Field(default=False, validation_alias=AliasChoices("isCheckedIn", "is_checked_in"))
    check_in_time: dt.datetime | None = Field(
        default=None, validation_alias=AliasChoices("checkInTime", "check_in_time")
    )
    check_out_time: dt.datetime | None = Field(
        default=None, validation_alias=AliasChoices("checkOutTime", "check_out_time")
    )
    session_state: str | None = Field(default=None, validation_alias=AliasChoices("sessionState", "session_state"))
    shift: Any = None
    hours_worked: float | None = Field(default=None, validation_alias=AliasChoices("hoursWorked", "hours_worked"))


class AttendanceResult(_In):
    id: str | None = Field(default=None, validation_alias=AliasChoices("id", "attendance_id", "attendanceId"))
    status: str | None = None
    check_in_time: dt.datetime | None = Field(
        default=None, validation_alias=AliasChoices("checkInTime", "check_in_time")
    )
    check_out_time: dt.datetime | None = Field(
        default=None, validation_alias=AliasChoices("checkOutTime", "check_out_time")
    )

    @field_validator("id", mode="before")
    @classmethod
    def _id_to_str(cls, v: Any) -> str | None:
        return None if v is None else str(v)


# --------------------------------------------------------------------------- leave
class HalfDayPeriod(StrEnum):
    FIRST_HALF = "FIRST_HALF"
    SECOND_HALF = "SECOND_HALF"


class LeaveStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    WITHDRAWN = "WITHDRAWN"


class LeaveType(_In):
    id: str = Field(validation_alias=AliasChoices("id", "leave_type_id", "leaveTypeId"))
    name: str = Field(validation_alias=AliasChoices("name", "leave_type_name", "leaveTypeName"))
    code: str | None = Field(default=None, validation_alias=AliasChoices("code", "short_code", "shortCode"))
    allow_half_day: bool = Field(default=True, validation_alias=AliasChoices("allow_half_day", "allowHalfDay"))
    is_active: bool = Field(default=True, validation_alias=AliasChoices("is_active", "isActive"))

    @field_validator("id", mode="before")
    @classmethod
    def _id_to_str(cls, v: Any) -> str:
        return str(v)


class LeaveBalance(_In):
    leave_type_id: str = Field(validation_alias=AliasChoices("leave_type_id", "leaveTypeId", "type_id"))
    leave_type_name: str = Field(
        default="", validation_alias=AliasChoices("leave_type_name", "leaveTypeName", "leave_type", "name")
    )
    code: str | None = Field(default=None, validation_alias=AliasChoices("code", "leave_type_code", "leaveTypeCode"))
    available: float = Field(
        default=0, validation_alias=AliasChoices("available", "balance", "remaining", "available_days")
    )
    used: float = Field(default=0, validation_alias=AliasChoices("used", "taken", "used_days"))
    pending: float = Field(default=0, validation_alias=AliasChoices("pending", "pending_days"))
    total: float | None = Field(
        default=None, validation_alias=AliasChoices("total", "entitled", "allocated", "total_days")
    )
    eligible: bool = Field(default=True, validation_alias=AliasChoices("eligible", "is_eligible", "isEligible"))
    ineligible_reason: str | None = Field(
        default=None, validation_alias=AliasChoices("ineligible_reason", "ineligibleReason")
    )

    @field_validator("leave_type_id", mode="before")
    @classmethod
    def _id_to_str(cls, v: Any) -> str:
        return str(v)


class BlackoutPeriod(_In):
    start_date: dt.date = Field(validation_alias=AliasChoices("start_date", "startDate", "start"))
    end_date: dt.date = Field(validation_alias=AliasChoices("end_date", "endDate", "end"))
    reason: str = Field(default="", validation_alias=AliasChoices("reason", "name", "description"))

    def contains(self, d: dt.date) -> bool:
        return self.start_date <= d <= self.end_date


class Holiday(_In):
    date: dt.date = Field(validation_alias=AliasChoices("date", "holiday_date", "holidayDate"))
    name: str = Field(default="Holiday", validation_alias=AliasChoices("name", "title", "description"))


_WEEKDAY_NAMES = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}


class LeavePolicy(_In):
    weekly_off_days: list[int] = Field(
        default_factory=lambda: [6], validation_alias=AliasChoices("weekly_off_days", "weeklyOffDays")
    )
    leave_year_basis: str | None = Field(
        default=None, validation_alias=AliasChoices("leave_year_basis", "leaveYearBasis")
    )
    blackout_periods: list[BlackoutPeriod] = Field(
        default_factory=list, validation_alias=AliasChoices("blackout_periods", "blackoutPeriods", "blackouts")
    )
    allow_past_dates: bool = Field(
        default=False, validation_alias=AliasChoices("allow_past_dates", "allowPastDates", "allow_backdated")
    )
    max_backdate_days: int = Field(default=0, validation_alias=AliasChoices("max_backdate_days", "maxBackdateDays"))
    effective_from: dt.date | None = Field(
        default=None, validation_alias=AliasChoices("effective_from", "effectiveFrom", "effective_date")
    )
    holidays: list[Holiday] = Field(default_factory=list)
    policy_text: str | None = Field(default=None, validation_alias=AliasChoices("policy_text", "description", "notes"))

    @field_validator("weekly_off_days", mode="before")
    @classmethod
    def _weekday_names(cls, v: Any) -> Any:
        """Normalise weekdays to Python ``date.weekday()`` ints (Mon=0 … Sun=6)."""
        if not isinstance(v, list):
            return v
        out: list[int] = []
        for item in v:
            if isinstance(item, str):
                key = item.strip().lower()
                if key in _WEEKDAY_NAMES:
                    out.append(_WEEKDAY_NAMES[key])
                elif key.isdigit():
                    out.append(int(key))
            elif isinstance(item, int):
                out.append(item)
        return out


class LeaveCreate(_Out):
    leave_type_id: str
    start_date: dt.date
    end_date: dt.date
    reason: str | None = Field(default=None, max_length=500)
    is_half_day: bool | None = None
    half_day_period: HalfDayPeriod | None = None


class LeaveRequest(_In):
    id: str = Field(validation_alias=AliasChoices("id", "request_id", "requestId", "leave_request_id"))
    employee_id: str | None = Field(default=None, validation_alias=AliasChoices("employee_id", "employeeId"))
    employee_name: str | None = Field(
        default=None, validation_alias=AliasChoices("employee_name", "employeeName", "requester_name")
    )
    leave_type_id: str | None = Field(default=None, validation_alias=AliasChoices("leave_type_id", "leaveTypeId"))
    leave_type_name: str | None = Field(
        default=None, validation_alias=AliasChoices("leave_type_name", "leaveTypeName", "leave_type")
    )
    start_date: dt.date = Field(validation_alias=AliasChoices("start_date", "startDate"))
    end_date: dt.date = Field(validation_alias=AliasChoices("end_date", "endDate"))
    days: float | None = Field(
        default=None, validation_alias=AliasChoices("days", "total_days", "totalDays", "number_of_days")
    )
    status: str = Field(default=LeaveStatus.PENDING.value)
    is_half_day: bool = Field(default=False, validation_alias=AliasChoices("is_half_day", "isHalfDay"))
    half_day_period: str | None = Field(default=None, validation_alias=AliasChoices("half_day_period", "halfDayPeriod"))
    reason: str | None = None
    rejection_reason: str | None = Field(
        default=None, validation_alias=AliasChoices("rejection_reason", "rejectionReason")
    )
    created_at: dt.datetime | None = Field(default=None, validation_alias=AliasChoices("created_at", "createdAt"))

    @field_validator("id", "employee_id", "leave_type_id", mode="before")
    @classmethod
    def _id_to_str(cls, v: Any) -> str | None:
        return None if v is None else str(v)

    @field_validator("status", mode="before")
    @classmethod
    def _upper(cls, v: Any) -> str:
        return str(v).upper() if v is not None else LeaveStatus.PENDING.value

    @property
    def is_active(self) -> bool:
        return self.status in (LeaveStatus.PENDING, LeaveStatus.APPROVED)

    def overlaps(self, start: dt.date, end: dt.date) -> bool:
        return self.start_date <= end and start <= self.end_date


class BatchValidationIssue(_In):
    date: dt.date | None = None
    code: str = "INVALID"
    message: str = ""


class BatchValidationResult(_In):
    valid: bool = Field(default=True, validation_alias=AliasChoices("valid", "is_valid", "isValid", "ok"))
    total_days: float | None = Field(default=None, validation_alias=AliasChoices("total_days", "totalDays"))
    issues: list[BatchValidationIssue] = Field(
        default_factory=list, validation_alias=AliasChoices("issues", "errors", "conflicts")
    )


class ApprovalDecisionResult(_In):
    id: str
    status: str

    @field_validator("id", mode="before")
    @classmethod
    def _id_to_str(cls, v: Any) -> str:
        return str(v)


class PolicyAnswer(BaseModel):
    """Grounded policy answer returned by the policy tool."""

    answer: str
    citations: list[dict[str, str]] = Field(default_factory=list)
    source: str = "hrms_policy_api"
