"""Async HTTPS client for the Ziantrix HRMS public API (``/api/v1``).

Rules this client enforces:

* It acts only as the logged-in employee, using the bearer token that is passed in. It has no service key.
* Every request carries the tenant header (``X-Tenant-Slug`` or ``X-Tenant-ID``).
* Reads are retried with exponential backoff on 5xx and connection errors. Writes are retried
  only when the connection failed *before* the request was sent (``ConnectError``/``ConnectTimeout``),
  so a write is never sent twice. Writes also carry an ``Idempotency-Key`` header.
* Tokens, bodies and PII are never logged.

Endpoints marked ``confirmed`` come from the HRMS contract we were given. Endpoints marked
``probe`` are best-effort. They degrade gracefully, and ``scripts/sync_openapi.py`` checks them.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import random
import time
from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from app.hrms.errors import (
    HRMSAuthError,
    HRMSError,
    HRMSForbiddenError,
    HRMSNotFoundError,
    HRMSNotSupportedError,
    HRMSUnavailableError,
    error_from_response,
)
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

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class HRMSEndpoints:
    """Paths relative to HRMS_BASE_URL (which already ends in ``/api/v1``)."""

    login: str = "/auth/token"  # confirmed by probe: form-encoded username/password
    refresh: str = "/auth/refresh"  # confirmed to exist (POST; {} -> REFRESH_TOKEN_MISSING)
    me: str = "/auth/me"  # probe
    attendance_status: str = "/attendance/current-status"  # confirmed
    check_in: str = "/attendance/check-in"  # confirmed
    check_out: str = "/attendance/check-out"  # confirmed
    leave_types: str = "/leave/types"  # probe (falls back to balances)
    leave_balances: str = "/leave/balances"  # confirmed
    leave_policies: str = "/leave/policies"  # confirmed
    holidays: str = "/holidays"  # probe (falls back to policy.holidays)
    leave_requests: str = "/leave/requests"  # confirmed (POST); GET list is probe
    leave_batch_validate: str = "/leave/requests/batch/validate"  # confirmed
    leave_cancel: str = ""  # empty = not exposed; set HRMS_LEAVE_CANCEL_PATH e.g. /leave/requests/{id}/cancel
    approvals: str = "/leave/approvals"  # confirmed
    approve: str = "/leave/requests/{id}/approve"  # confirmed
    reject: str = "/leave/requests/{id}/reject"  # confirmed


def _unwrap(payload: Any) -> Any:
    """Strip common envelopes: ``{"data": ...}``, ``{"items": [...]}``, ``{"results": [...]}``."""
    if isinstance(payload, dict):
        for key in ("data", "items", "results", "balances", "leave_types", "requests", "approvals", "holidays"):
            if key in payload and len(payload) <= 6:
                inner = payload[key]
                if isinstance(inner, (list, dict)):
                    return _unwrap(inner) if isinstance(inner, dict) and "data" in inner else inner
    return payload


def _as_list(payload: Any) -> list[Any]:
    data = _unwrap(payload)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    return []


def _jwt_claims(token: str) -> dict[str, Any]:
    """Read (not verify) JWT claims. Used only for display info. The HRMS verifies every call."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part.encode()))
    except Exception:  # noqa: BLE001 - opaque tokens are fine
        return {}


class HttpHRMSClient:
    """Real HRMS client. One instance per process; it is safe to share across sessions."""

    def __init__(
        self,
        base_url: str,
        *,
        tenant_slug: str = "",
        tenant_id: str = "",
        timeout_s: float = 10.0,
        max_retries: int = 2,
        endpoints: HRMSEndpoints | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        write_source: str = "voice_agent",
        write_note: str = "Filed via Ziantrix VoiceHR",
    ) -> None:
        headers = {"Accept": "application/json", "User-Agent": "ziantrix-voicehr/1.0"}
        if tenant_slug:
            headers["X-Tenant-Slug"] = tenant_slug
        if tenant_id:
            headers["X-Tenant-ID"] = tenant_id
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(timeout_s, connect=min(5.0, timeout_s)),
            transport=transport,
        )
        self._retries = max_retries
        self.ep = endpoints or HRMSEndpoints()
        self.write_source = write_source
        self.write_note = write_note

    @property
    def supports_cancel(self) -> bool:
        return bool(self.ep.leave_cancel)

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ core
    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None,
        json_body: Any = None,
        data: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        idempotent: bool,
    ) -> Any:
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        attempt = 0
        while True:
            started = time.perf_counter()
            try:
                resp = await self._http.request(method, path, json=json_body, data=data, params=params, headers=hdrs)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # Never reached the server: safe to retry for reads and writes.
                if attempt < self._retries:
                    await self._backoff(attempt)
                    attempt += 1
                    continue
                raise HRMSUnavailableError("HR system is not reachable right now") from exc
            except httpx.TimeoutException as exc:
                # The request may have been processed: only reads are retried.
                if idempotent and attempt < self._retries:
                    await self._backoff(attempt)
                    attempt += 1
                    continue
                raise HRMSUnavailableError("HR system timed out") from exc
            except httpx.HTTPError as exc:
                raise HRMSUnavailableError("HR system connection error") from exc

            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            log.debug("hrms.call", method=method, path=_template(path), status=resp.status_code, ms=elapsed_ms)
            if resp.status_code >= 500 and idempotent and attempt < self._retries:
                await self._backoff(attempt)
                attempt += 1
                continue
            if resp.status_code >= 400:
                try:
                    body = resp.json()
                except ValueError:
                    body = None
                raise error_from_response(resp.status_code, body)
            if resp.status_code == 204 or not resp.content:
                return None
            try:
                return resp.json()
            except ValueError as exc:
                raise HRMSError("HR system returned an unreadable response", status=502) from exc

    @staticmethod
    async def _backoff(attempt: int) -> None:
        await asyncio.sleep(min(2.0, 0.2 * (2**attempt)) + random.uniform(0, 0.1))

    def _write_headers(self, idempotency_key: str) -> dict[str, str]:
        return {"Idempotency-Key": idempotency_key, "Content-Type": "application/json"}

    # ------------------------------------------------------------------ auth
    async def login(self, username: str, password: str) -> TokenPair:
        payload = await self._request(
            "POST",
            self.ep.login,
            token=None,
            data={"username": username, "password": password},
            headers={"X-Ziantrix-Client": "mobile"},
            idempotent=False,
        )
        return TokenPair.model_validate(_unwrap(payload))

    async def refresh(self, refresh_token: str) -> TokenPair:
        payload = await self._request(
            "POST", self.ep.refresh, token=None, json_body={"refresh_token": refresh_token},
            headers={"X-Ziantrix-Client": "mobile"}, idempotent=False,
        )
        return TokenPair.model_validate(_unwrap(payload))

    async def get_profile(self, token: str) -> UserProfile:
        raw: dict[str, Any] = {}
        try:
            me = _unwrap(await self._request("GET", self.ep.me, token=token, idempotent=True))
            if isinstance(me, dict):
                raw = dict(me.get("user", me)) if isinstance(me.get("user"), dict) else dict(me)
        except (HRMSNotFoundError, HRMSNotSupportedError):
            raw = {}
        claims = _jwt_claims(token)
        merged = {**{k: v for k, v in claims.items() if k in ("sub", "name", "email", "role", "tenant_id")}, **raw}
        if not any(k in merged for k in ("employee_id", "employeeId", "id", "sub")):
            raise HRMSAuthError("Could not identify the employee for this token")
        profile = UserProfile.model_validate(merged)
        if not profile.is_manager:
            profile.is_manager = await self._probe_manager(token)
        if profile.is_manager and profile.role == "employee":
            profile.role = "manager"
        return profile

    async def _probe_manager(self, token: str) -> bool:
        try:
            await self._request("GET", self.ep.approvals, token=token, idempotent=True)
            return True
        except (HRMSForbiddenError, HRMSAuthError, HRMSNotFoundError):
            return False

    # ------------------------------------------------------------ attendance
    async def get_attendance_status(self, token: str) -> AttendanceStatus:
        return AttendanceStatus.model_validate(
            _unwrap(await self._request("GET", self.ep.attendance_status, token=token, idempotent=True)) or {}
        )

    async def _attendance_write(self, path: str, token: str, body: AttendanceWrite, key: str) -> AttendanceResult:
        b = body.model_copy(update={"source": body.source or self.write_source, "notes": body.notes or self.write_note})
        payload = await self._request(
            "POST", path, token=token, json_body=b.model_dump(mode="json", exclude_none=True),
            headers=self._write_headers(key), idempotent=False,
        )
        return AttendanceResult.model_validate(_unwrap(payload) or {})

    async def check_in(self, token: str, body: AttendanceWrite, *, idempotency_key: str) -> AttendanceResult:
        return await self._attendance_write(self.ep.check_in, token, body, idempotency_key)

    async def check_out(self, token: str, body: AttendanceWrite, *, idempotency_key: str) -> AttendanceResult:
        return await self._attendance_write(self.ep.check_out, token, body, idempotency_key)

    # ------------------------------------------------------------------ leave
    async def get_leave_balances(self, token: str, *, include_ineligible: bool = True) -> list[LeaveBalance]:
        payload = await self._request(
            "GET", self.ep.leave_balances, token=token,
            params={"include_ineligible": str(include_ineligible).lower()}, idempotent=True,
        )
        return [LeaveBalance.model_validate(x) for x in _as_list(payload)]

    async def list_leave_types(self, token: str) -> list[LeaveType]:
        try:
            payload = await self._request("GET", self.ep.leave_types, token=token, idempotent=True)
            types_ = [LeaveType.model_validate(x) for x in _as_list(payload)]
            if types_:
                return [t for t in types_ if t.is_active]
        except (HRMSNotFoundError, HRMSNotSupportedError):
            pass
        # Fallback: the balances endpoint lists every type the employee holds.
        balances = await self.get_leave_balances(token, include_ineligible=True)
        return [LeaveType(id=b.leave_type_id, name=b.leave_type_name, code=b.code) for b in balances]

    async def get_leave_policy(self, token: str) -> LeavePolicy:
        payload = _unwrap(await self._request("GET", self.ep.leave_policies, token=token, idempotent=True))
        if isinstance(payload, list):  # several policies: take the one currently effective
            today = dt.date.today()
            candidates = [LeavePolicy.model_validate(p) for p in payload]
            effective = [p for p in candidates if not p.effective_from or p.effective_from <= today]
            return (effective or candidates or [LeavePolicy()])[-1]
        return LeavePolicy.model_validate(payload or {})

    async def list_holidays(self, token: str, year: int) -> list[Holiday]:
        try:
            payload = await self._request("GET", self.ep.holidays, token=token, params={"year": year}, idempotent=True)
            return [Holiday.model_validate(x) for x in _as_list(payload)]
        except (HRMSNotFoundError, HRMSNotSupportedError):
            policy = await self.get_leave_policy(token)
            return [h for h in policy.holidays if h.date.year == year]

    async def list_my_leave_requests(self, token: str, *, since: dt.date | None = None) -> list[LeaveRequest]:
        params: dict[str, Any] = {}
        if since:
            params["from_date"] = since.isoformat()
        payload = await self._request("GET", self.ep.leave_requests, token=token, params=params, idempotent=True)
        return [LeaveRequest.model_validate(x) for x in _as_list(payload)]

    async def validate_leave(self, token: str, body: LeaveCreate) -> BatchValidationResult | None:
        days: list[dt.date] = []
        d = body.start_date
        while d <= body.end_date and len(days) < 31:
            days.append(d)
            d += dt.timedelta(days=1)
        req = {
            "leave_type_id": body.leave_type_id,
            "dates": [x.isoformat() for x in days],
            "reason": body.reason,
            "is_half_day": body.is_half_day,
            "half_day_period": body.half_day_period.value if body.half_day_period else None,
        }
        try:
            payload = await self._request(
                "POST", self.ep.leave_batch_validate, token=token,
                json_body={k: v for k, v in req.items() if v is not None}, idempotent=True,
            )
        except (HRMSNotFoundError, HRMSNotSupportedError):
            return None
        except HRMSError as exc:
            if exc.status == 422 and not exc.field_errors:
                return None  # request shape mismatch: deterministic local validation still applies
            raise
        return BatchValidationResult.model_validate(_unwrap(payload) or {})

    async def create_leave_request(self, token: str, body: LeaveCreate, *, idempotency_key: str) -> LeaveRequest:
        b = body.model_dump(mode="json", exclude_none=True)
        if not b.get("reason"):
            b["reason"] = self.write_note
        payload = await self._request(
            "POST", self.ep.leave_requests, token=token, json_body=b,
            headers=self._write_headers(idempotency_key), idempotent=False,
        )
        return LeaveRequest.model_validate(_unwrap(payload))

    async def cancel_leave_request(self, token: str, request_id: str, *, idempotency_key: str) -> LeaveRequest:
        if not self.ep.leave_cancel:
            raise HRMSNotSupportedError("This HR system does not allow withdrawing a leave request by voice")
        payload = await self._request(
            "PUT", self.ep.leave_cancel.format(id=request_id), token=token, json_body={"notes": self.write_note},
            headers=self._write_headers(idempotency_key), idempotent=False,
        )
        return LeaveRequest.model_validate(_unwrap(payload))

    # -------------------------------------------------------------- approvals
    async def list_pending_approvals(self, token: str) -> list[LeaveRequest]:
        payload = await self._request("GET", self.ep.approvals, token=token, idempotent=True)
        return [LeaveRequest.model_validate(x) for x in _as_list(payload)]

    async def approve_leave(
        self, token: str, request_id: str, *, notes: str | None, idempotency_key: str
    ) -> ApprovalDecisionResult:
        payload = await self._request(
            "PUT", self.ep.approve.format(id=request_id), token=token,
            json_body={"notes": notes or self.write_note}, headers=self._write_headers(idempotency_key),
            idempotent=False,
        )
        data = _unwrap(payload) or {}
        return ApprovalDecisionResult.model_validate({"id": request_id, "status": "APPROVED", **data})

    async def reject_leave(
        self, token: str, request_id: str, *, rejection_reason: str, idempotency_key: str
    ) -> ApprovalDecisionResult:
        payload = await self._request(
            "PUT", self.ep.reject.format(id=request_id), token=token,
            json_body={"rejection_reason": rejection_reason}, headers=self._write_headers(idempotency_key),
            idempotent=False,
        )
        data = _unwrap(payload) or {}
        return ApprovalDecisionResult.model_validate({"id": request_id, "status": "REJECTED", **data})


def _template(path: str) -> str:
    """Collapse ids in paths for logging (``/leave/requests/123/approve`` → ``/leave/requests/{id}/approve``)."""
    parts = path.split("/")
    return "/".join("{id}" if (p.isdigit() or len(p) >= 16) else p for p in parts)
