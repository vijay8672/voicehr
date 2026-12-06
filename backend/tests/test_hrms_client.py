"""Real HRMS client against respx mocks: auth, envelopes, errors (401/403/409/422/5xx), retries, headers."""

import datetime as dt
import json

import httpx
import pytest
import respx

from app.hrms.client import HttpHRMSClient
from app.hrms.errors import (
    HRMSAuthError,
    HRMSConflictError,
    HRMSForbiddenError,
    HRMSNotSupportedError,
    HRMSUnavailableError,
    HRMSValidationError,
)
from app.hrms.models import AttendanceWrite, LeaveCreate

BASE = "https://hrms.test/api/v1"


@pytest.fixture
def client():
    c = HttpHRMSClient(BASE, tenant_slug="acme", max_retries=2)
    yield c


def _problem(status: int, error: str, detail: str) -> httpx.Response:
    return httpx.Response(status, json={"type": "x", "title": "t", "status": status, "detail": detail,
                                        "error": error, "request_id": "r1"})


@respx.mock
async def test_login_form_encoded_with_mobile_header(client) -> None:
    route = respx.post(f"{BASE}/auth/token").mock(return_value=httpx.Response(200, json={
        "access_token": "eyJh.eyJz.sig", "refresh_token": "r", "token_type": "bearer"}))
    tp = await client.login("priya@acme.in", "pw")
    req = route.calls.last.request
    assert req.headers["X-Ziantrix-Client"] == "mobile"
    assert req.headers["X-Tenant-Slug"] == "acme"
    assert req.headers["content-type"].startswith("application/x-www-form-urlencoded")
    assert b"username=priya%40acme.in" in req.content
    assert tp.access_token == "eyJh.eyJz.sig" and "redacted" in repr(tp)


@respx.mock
async def test_login_401(client) -> None:
    respx.post(f"{BASE}/auth/token").mock(return_value=_problem(401, "UNAUTHORIZED", "Incorrect email or password"))
    with pytest.raises(HRMSAuthError):
        await client.login("x", "y")


@respx.mock
async def test_attendance_status_camel_case_and_bearer(client) -> None:
    route = respx.get(f"{BASE}/attendance/current-status").mock(return_value=httpx.Response(200, json={
        "isCheckedIn": True, "checkInTime": "2026-12-03T03:45:00Z", "sessionState": "ACTIVE", "hoursWorked": 1.5}))
    s = await client.get_attendance_status("tok")
    assert route.calls.last.request.headers["Authorization"] == "Bearer tok"
    assert s.is_checked_in and s.hours_worked == 1.5 and s.check_in_time.year == 2026


@respx.mock
async def test_balances_unwrap_envelope(client) -> None:
    respx.get(f"{BASE}/leave/balances").mock(return_value=httpx.Response(200, json={"data": [
        {"leaveTypeId": 7, "leaveTypeName": "Casual Leave", "balance": 4.5, "used": 3}]}))
    b = await client.get_leave_balances("tok")
    assert b[0].leave_type_id == "7" and b[0].available == 4.5


@respx.mock
async def test_leave_types_fall_back_to_balances(client) -> None:
    respx.get(f"{BASE}/leave/types").mock(return_value=httpx.Response(404, json={"detail": "nf"}))
    respx.get(f"{BASE}/leave/balances").mock(return_value=httpx.Response(200, json=[
        {"leave_type_id": "cl", "leave_type_name": "Casual Leave", "available": 2}]))
    t = await client.list_leave_types("tok")
    assert t[0].id == "cl" and t[0].name == "Casual Leave"


@respx.mock
async def test_create_leave_sends_idempotency_key_and_note(client) -> None:
    route = respx.post(f"{BASE}/leave/requests").mock(return_value=httpx.Response(201, json={
        "id": 99, "start_date": "2026-12-04", "end_date": "2026-12-04", "status": "pending"}))
    r = await client.create_leave_request(
        "tok", LeaveCreate(leave_type_id="cl", start_date=dt.date(2026, 12, 4), end_date=dt.date(2026, 12, 4)),
        idempotency_key="k1")
    req = route.calls.last.request
    body = json.loads(req.content)
    assert req.headers["Idempotency-Key"] == "k1"
    assert body["reason"] == "Filed via Ziantrix VoiceHR" and body["start_date"] == "2026-12-04"
    assert r.id == "99" and r.status == "PENDING"


@respx.mock
async def test_check_in_sets_source_and_notes(client) -> None:
    route = respx.post(f"{BASE}/attendance/check-in").mock(return_value=httpx.Response(200, json={"id": 5}))
    await client.check_in("tok", AttendanceWrite(coordinates="17.1,78.2"), idempotency_key="k")
    body = json.loads(route.calls.last.request.content)
    assert body == {"coordinates": "17.1,78.2", "source": "voice_agent", "notes": "Filed via Ziantrix VoiceHR"}


@respx.mock
@pytest.mark.parametrize(("status", "exc"), [(403, HRMSForbiddenError), (409, HRMSConflictError),
                                             (422, HRMSValidationError)])
async def test_write_errors_map_and_do_not_retry(client, status, exc) -> None:
    route = respx.put(f"{BASE}/leave/requests/1/approve").mock(return_value=_problem(status, "E", "nope"))
    with pytest.raises(exc) as ei:
        await client.approve_leave("tok", "1", notes=None, idempotency_key="k")
    assert ei.value.detail == "nope"
    assert route.call_count == 1


@respx.mock
async def test_reads_retry_on_5xx(client, monkeypatch) -> None:
    monkeypatch.setattr(HttpHRMSClient, "_backoff", staticmethod(_no_sleep))
    route = respx.get(f"{BASE}/leave/policies").mock(side_effect=[
        httpx.Response(503), httpx.Response(502), httpx.Response(200, json={"weekly_off_days": ["sunday"]})])
    p = await client.get_leave_policy("tok")
    assert route.call_count == 3 and p.weekly_off_days == [6]


@respx.mock
async def test_writes_do_not_retry_on_5xx(client, monkeypatch) -> None:
    monkeypatch.setattr(HttpHRMSClient, "_backoff", staticmethod(_no_sleep))
    route = respx.post(f"{BASE}/attendance/check-out").mock(return_value=httpx.Response(503))
    with pytest.raises(HRMSUnavailableError):
        await client.check_out("tok", AttendanceWrite(), idempotency_key="k")
    assert route.call_count == 1


@respx.mock
async def test_writes_retry_on_connect_error(client, monkeypatch) -> None:
    monkeypatch.setattr(HttpHRMSClient, "_backoff", staticmethod(_no_sleep))
    route = respx.post(f"{BASE}/attendance/check-out").mock(side_effect=[
        httpx.ConnectError("down"), httpx.Response(200, json={"id": 1})])
    await client.check_out("tok", AttendanceWrite(), idempotency_key="k")
    assert route.call_count == 2


@respx.mock
async def test_reject_body_and_cancel_unsupported(client) -> None:
    route = respx.put(f"{BASE}/leave/requests/7/reject").mock(return_value=httpx.Response(200, json={}))
    res = await client.reject_leave("tok", "7", rejection_reason="shutdown week", idempotency_key="k")
    assert json.loads(route.calls.last.request.content) == {"rejection_reason": "shutdown week"}
    assert res.status == "REJECTED"
    assert client.supports_cancel is False
    with pytest.raises(HRMSNotSupportedError):
        await client.cancel_leave_request("tok", "7", idempotency_key="k")


@respx.mock
async def test_profile_from_me_and_manager_probe(client) -> None:
    respx.get(f"{BASE}/auth/me").mock(return_value=httpx.Response(200, json={
        "user": {"id": 42, "full_name": "Anil Sharma", "role": "employee"}}))
    respx.get(f"{BASE}/leave/approvals").mock(return_value=httpx.Response(200, json=[]))
    p = await client.get_profile("tok")
    assert p.employee_id == "42" and p.name == "Anil Sharma" and p.is_manager and p.role == "manager"


@respx.mock
async def test_profile_403_on_approvals_means_employee(client) -> None:
    respx.get(f"{BASE}/auth/me").mock(return_value=httpx.Response(200, json={"id": 1, "name": "Ravi"}))
    respx.get(f"{BASE}/leave/approvals").mock(return_value=_problem(403, "FORBIDDEN", "no"))
    p = await client.get_profile("tok")
    assert not p.is_manager


async def _no_sleep(_: int) -> None:
    return None
