"""Scripted end-to-end flows in MOCK_HRMS mode (the same server code that runs behind Gemini Live)."""

import asyncio
import datetime as dt

from app.agent.confirmation import PendingStatus
from app.hrms.fake import FakeHRMS


async def test_apply_leave_happy_path_telugu(make_harness, fake: FakeHRMS, deps) -> None:
    h = await make_harness("priya")
    h.user("naaku repu casual leave kavali")
    prep = await h.prepare_and_readback("prepare_leave_request", leave_type="casual", start_date="repu")
    assert prep["status"] == "awaiting_confirmation"
    assert "Friday, 4 December 2026" in prep["readback"]
    h.user("avunu, cheyyi")
    done = await h.call("confirm_pending_action", pending_action_id=prep["pending_action_id"])
    assert done["status"] == "done" and done["hrms_ref"].startswith("LR")
    req = fake.requests[done["hrms_ref"]]
    assert req.start_date == dt.date(2026, 12, 4) and req.status == "PENDING" and req.employee_id == "E1001"
    kinds = [e["kind"] for e in h.timeline()]
    assert {"tool", "confirmation", "hrms_write", "notification"} <= set(kinds)
    audit = deps.audit.for_user("demo", h.conv.ctx.user_hash)
    assert audit[0]["kind"] == "leave_request" and audit[0]["hrms_ref"] == done["hrms_ref"]
    assert audit[0]["language"] == "te-en"  # the conversation is Tenglish; "avunu, cheyyi" does not switch it
    assert h.conv.metrics.successful_writes == 1


async def test_insufficient_balance_hindi(make_harness, fake: FakeHRMS) -> None:
    h = await make_harness("ravi")
    h.user("mujhe kal se do din ki casual leave chahiye")
    res = await h.call("prepare_leave_request", leave_type="casual", start_date="kal", num_days=2)
    assert res["status"] == "out_of_policy" and res["reason_codes"] == ["INSUFFICIENT_BALANCE"]
    assert any("Sick Leave" in a for a in res["alternatives"])
    assert not h.conv.ctx.pending.history  # nothing prepared
    assert h.conv.metrics.out_of_policy == 1


async def test_overlapping_leave(make_harness) -> None:
    h = await make_harness("priya")
    h.user("next week friday leave kavali")
    res = await h.call("prepare_leave_request", leave_type="casual", start_date="2026-12-11")
    assert res["reason_codes"] == ["DUPLICATE_REQUEST"]


async def test_blackout_date(make_harness) -> None:
    h = await make_harness("suresh")
    h.user("15 tareekh ko chutti chahiye")
    res = await h.call("prepare_leave_request", leave_type="casual", start_date="15 tareekh")
    assert res["reason_codes"] == ["BLACKOUT_PERIOD"]
    assert "stock audit" in res["message"]


async def test_correction_mid_flow(make_harness, fake: FakeHRMS) -> None:
    h = await make_harness("priya")
    h.user("ee shukravaram casual leave")
    first = await h.prepare_and_readback("prepare_leave_request", leave_type="casual", start_date="ee shukravaram")
    h.user("no, Thursday not Friday")
    # Even if the model tried to confirm, the server refuses and cancels the old action.
    refused = await h.call("confirm_pending_action", pending_action_id=first["pending_action_id"])
    assert refused["status"] == "refused" and refused["reason_code"] == "USER_CORRECTION"
    second = await h.prepare_and_readback("prepare_leave_request", leave_type="casual", start_date="next thursday")
    assert "Thursday, 10 December 2026" in second["readback"]
    h.user("haan correct")
    done = await h.call("confirm_pending_action", pending_action_id=second["pending_action_id"])
    assert done["status"] == "done"
    assert fake.requests[done["hrms_ref"]].start_date == dt.date(2026, 12, 10)
    assert h.pending_status(first["pending_action_id"]) == PendingStatus.CANCELLED
    assert len([r for r in fake.requests.values() if r.employee_id == "E1001"]) == 2  # seed + one new


async def test_no_write_without_confirmation(make_harness, fake: FakeHRMS) -> None:
    h = await make_harness("priya")
    n_before = len(fake.requests)
    h.user("repu leave")
    prep = await h.call("prepare_leave_request", leave_type="casual", start_date="repu")
    r1 = await h.call("confirm_pending_action", pending_action_id=prep["pending_action_id"])
    assert r1["reason_code"] == "READBACK_NOT_DELIVERED"
    h.say(prep["readback"])
    r2 = await h.call("confirm_pending_action", pending_action_id=prep["pending_action_id"])
    assert r2["reason_code"] == "NO_USER_CONFIRMATION_YET"
    assert len(fake.requests) == n_before


async def test_double_confirm_is_idempotent(make_harness, fake: FakeHRMS) -> None:
    h = await make_harness("priya")
    h.user("repu sick leave")
    prep = await h.prepare_and_readback("prepare_leave_request", leave_type="sick", start_date="repu")
    h.user("yes")
    pid = prep["pending_action_id"]
    a, b = await asyncio.gather(h.call("confirm_pending_action", pending_action_id=pid),
                                h.call("confirm_pending_action", pending_action_id=pid))
    assert a["hrms_ref"] == b["hrms_ref"]
    assert sum(1 for r in fake.requests.values() if r.employee_id == "E1001" and r.leave_type_id == "lt_sl") == 1


async def test_manager_approve(make_harness, fake: FakeHRMS) -> None:
    h = await make_harness("anil")
    h.user("Suresh ki leave approve karo")
    prep = await h.prepare_and_readback("prepare_approval_decision", employee_name="Suresh", decision="approve")
    assert prep["status"] == "awaiting_confirmation" and "Approve Suresh Yadav" in prep["readback"]
    h.user("haan")
    done = await h.call("confirm_pending_action", pending_action_id=prep["pending_action_id"])
    assert done["status"] == "done"
    assert fake.requests["LR5001"].status == "APPROVED"


async def test_manager_reject_with_reason_and_employee_is_told(make_harness, fake: FakeHRMS) -> None:
    emp = await make_harness("priya")
    emp.user("repu casual leave")
    prep = await emp.prepare_and_readback("prepare_leave_request", leave_type="casual", start_date="repu")
    emp.user("sare")
    sub = await emp.call("confirm_pending_action", pending_action_id=prep["pending_action_id"])
    announced: list[str] = []

    async def announce(text: str) -> None:
        announced.append(text)

    emp.conv.start_watch(announce)

    mgr = await make_harness("anil")
    mgr.user("Priya leave reject cheyyi")
    need = await mgr.call("prepare_approval_decision", employee_name="Priya", decision="reject")
    assert need["reason_codes"] == ["REASON_REQUIRED"]
    mgr.say(need["message"])
    mgr.user("reason shutdown week")
    prep2 = await mgr.prepare_and_readback("prepare_approval_decision", employee_name="Priya", decision="reject",
                                           reason="shutdown week")
    assert "with reason: shutdown week" in prep2["readback"]
    mgr.user("sare")
    done = await mgr.call("confirm_pending_action", pending_action_id=prep2["pending_action_id"])
    assert done["status"] == "done"
    assert fake.requests[sub["hrms_ref"]].status == "REJECTED"
    assert fake.requests[sub["hrms_ref"]].rejection_reason == "shutdown week"
    for _ in range(50):
        if announced:
            break
        await asyncio.sleep(0.02)
    await emp.conv.close()
    assert announced and "rejected" in announced[0] and "shutdown week" in announced[0]


async def test_employee_cannot_use_manager_tools(make_harness) -> None:
    h = await make_harness("ravi")
    res = await h.call("prepare_approval_decision", employee_name="Priya", decision="approve")
    assert res["error_code"] == "FORBIDDEN"
    res2 = await h.call("list_pending_approvals")
    assert res2["error_code"] == "FORBIDDEN"


async def test_manager_cannot_act_outside_queue(make_harness) -> None:
    h = await make_harness("anil")
    res = await h.call("prepare_approval_decision", request_id="LR5002", decision="approve")  # already approved
    assert res["reason_codes"] == ["REQUEST_NOT_IN_YOUR_QUEUE"]


async def test_check_in_and_out(make_harness, fake: FakeHRMS) -> None:
    h = await make_harness("priya")
    h.conv.set_location(17.385, 78.4867, 12.0)
    h.user("check in cheyyi")
    prep = await h.prepare_and_readback("prepare_check_in")
    assert "with your current location" in prep["readback"]
    h.user("ok")
    done = await h.call("confirm_pending_action", pending_action_id=prep["pending_action_id"])
    assert done["status"] == "done"
    write = fake.attendance["E1001"].writes[-1]
    assert write["coordinates"] == "17.385000,78.486700"
    again = await h.call("prepare_check_in")
    assert again["reason_codes"] == ["ALREADY_CHECKED_IN"]
    status = await h.call("get_my_attendance_status")
    assert status["checked_in"] is True
    h.user("check out")
    prep_out = await h.prepare_and_readback("prepare_check_out")
    h.user("haan")
    assert (await h.call("confirm_pending_action", pending_action_id=prep_out["pending_action_id"]))["status"] == "done"
    assert (await h.call("get_my_attendance_status"))["checked_in"] is False


async def test_unclear_request_asks_clarification(make_harness) -> None:
    h = await make_harness("priya")
    h.user("leave… (noise)… sometime")
    res = await h.call("prepare_leave_request", leave_type="leave", start_date="sometime")
    assert res["status"] == "needs_clarification" and res["reason_codes"] == ["LEAVE_TYPE_UNKNOWN"]
    assert "Casual Leave" in res["options"]
    res2 = await h.call("prepare_leave_request", leave_type="casual", start_date="sometime")
    assert res2["reason_codes"] == ["DATE_UNCLEAR"]
    assert h.conv.metrics.clarifications == 2


async def test_out_of_policy_then_escalate(make_harness, deps) -> None:
    h = await make_harness("suresh")
    h.user("mujhe earned leave chahiye somvar ko")
    res = await h.call("prepare_leave_request", leave_type="earned", start_date="somvar")
    assert res["reason_codes"] == ["NOT_ELIGIBLE"]
    h.user("but it is urgent, family emergency")
    esc = await h.call("escalate_to_hr", summary="Employee on probation requests earned leave on Monday for "
                                                  "a family emergency.", category="leave_exception")
    assert esc["status"] == "escalated" and esc["ticket"].startswith("AUD-")
    assert deps.audit.for_user("demo", h.conv.ctx.user_hash)[0]["kind"] == "escalation"
    assert h.conv.metrics.escalations == 1


async def test_undo_last_action(make_harness, fake: FakeHRMS) -> None:
    h = await make_harness("priya")
    h.user("repu casual leave")
    prep = await h.prepare_and_readback("prepare_leave_request", leave_type="casual", start_date="repu")
    h.user("yes")
    done = await h.call("confirm_pending_action", pending_action_id=prep["pending_action_id"])
    h.say("Submitted")
    h.user("wait, undo that")
    undo = await h.prepare_and_readback("undo_last_action")
    assert undo["status"] == "awaiting_confirmation"
    h.user("yes")
    res = await h.call("confirm_pending_action", pending_action_id=undo["pending_action_id"])
    assert res["status"] == "done"
    assert fake.requests[done["hrms_ref"]].status == "CANCELLED"


async def test_policy_question_uses_hrms_fallback(make_harness) -> None:
    h = await make_harness("ravi")
    res = await h.call("get_leave_policy", question="When is the stock audit blackout?")
    assert res["status"] == "ok" and res["source"] == "hrms_policy_api"
    assert "Blackout" in res["hrms_facts"] and res["citations"]


async def test_invalid_args_rejected(make_harness) -> None:
    h = await make_harness("priya")
    res = await h.call("prepare_leave_request", leave_type="casual", start_date="repu", num_days=99)
    assert res["error_code"] == "INVALID_ARGUMENTS"
    res2 = await h.call("prepare_leave_request", leave_type="casual", start_date="repu", employee_id="E1002")
    assert res2["error_code"] == "INVALID_ARGUMENTS"  # no cross-employee identifiers accepted
