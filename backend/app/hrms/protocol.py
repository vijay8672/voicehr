"""The single interface VoiceHR uses to talk to the HRMS.

Both :class:`app.hrms.client.HttpHRMSClient` (real, over HTTPS) and
:class:`app.hrms.fake.FakeHRMS` (in-memory, for MOCK_HRMS=true) implement it.
Every call takes the *employee's own* bearer token: VoiceHR never acts with an
admin or service credential on behalf of a user.
"""

from __future__ import annotations

import datetime as dt
from typing import Protocol, runtime_checkable

from app.hrms.models import (
    ApprovalDecisionResult,
    AttendanceResult,
    AttendanceStatus,
    AttendanceWrite,
    BatchValidationResult,
    Holiday,
    LeaveBalance,
    LeaveCreate,
    LeavePolicy,
    LeaveRequest,
    LeaveType,
    TokenPair,
    UserProfile,
)


@runtime_checkable
class HRMSClient(Protocol):
    @property
    def supports_cancel(self) -> bool:
        """True when the HRMS exposes a cancel/withdraw endpoint for pending leave."""
        ...

    async def login(self, username: str, password: str) -> TokenPair: ...

    async def refresh(self, refresh_token: str) -> TokenPair: ...

    async def get_profile(self, token: str) -> UserProfile: ...

    async def get_attendance_status(self, token: str) -> AttendanceStatus: ...

    async def check_in(self, token: str, body: AttendanceWrite, *, idempotency_key: str) -> AttendanceResult: ...

    async def check_out(self, token: str, body: AttendanceWrite, *, idempotency_key: str) -> AttendanceResult: ...

    async def list_leave_types(self, token: str) -> list[LeaveType]: ...

    async def get_leave_balances(self, token: str, *, include_ineligible: bool = True) -> list[LeaveBalance]: ...

    async def get_leave_policy(self, token: str) -> LeavePolicy: ...

    async def list_holidays(self, token: str, year: int) -> list[Holiday]: ...

    async def list_my_leave_requests(self, token: str, *, since: dt.date | None = None) -> list[LeaveRequest]: ...

    async def validate_leave(self, token: str, body: LeaveCreate) -> BatchValidationResult | None:
        """Server-side preview validation; ``None`` if the HRMS has no validate endpoint."""
        ...

    async def create_leave_request(self, token: str, body: LeaveCreate, *, idempotency_key: str) -> LeaveRequest: ...

    async def cancel_leave_request(self, token: str, request_id: str, *, idempotency_key: str) -> LeaveRequest: ...

    async def list_pending_approvals(self, token: str) -> list[LeaveRequest]: ...

    async def approve_leave(
        self, token: str, request_id: str, *, notes: str | None, idempotency_key: str
    ) -> ApprovalDecisionResult: ...

    async def reject_leave(
        self, token: str, request_id: str, *, rejection_reason: str, idempotency_key: str
    ) -> ApprovalDecisionResult: ...

    async def aclose(self) -> None: ...
