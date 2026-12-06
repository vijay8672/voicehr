import datetime as dt

import pytest

from app.agent.validation import LeaveArgs, Verdict, match_leave_type, validate_leave
from app.hrms.fake import FAKE_PASSWORD, FakeHRMS

from .conftest import TODAY


async def _ctx(fake: FakeHRMS, user: str):
    tok = (await fake.login(user, FAKE_PASSWORD)).access_token
    policy = await fake.get_leave_policy(tok)
    return dict(
        today=TODAY,
        types=await fake.list_leave_types(tok),
        balances=await fake.get_leave_balances(tok),
        policy=policy,
        holidays=[h.date for h in policy.holidays],
        existing=await fake.list_my_leave_requests(tok),
    )


async def test_ok_readback_mentions_absolute_date_and_balance(fake: FakeHRMS) -> None:
    v = validate_leave(LeaveArgs(leave_type="casual", start_date="repu"), **await _ctx(fake, "priya"))
    assert v.verdict == Verdict.OK
    assert "Friday, 4 December 2026" in v.readback
    assert "4 Casual Leave left" in v.readback and v.readback.endswith("Shall I go ahead?")
    assert v.body is not None and v.body.start_date == dt.date(2026, 12, 4)


async def test_range_skips_sunday_and_holiday(fake: FakeHRMS) -> None:
    v = validate_leave(LeaveArgs(leave_type="EL", start_date="2026-12-24", end_date="2026-12-28"),
                       **await _ctx(fake, "priya"))
    assert v.verdict == Verdict.OK
    assert v.days == 3
    assert any("holiday" in s for s in v.skipped) and any("weekly off" in s for s in v.skipped)


async def test_num_days_counts_working_days(fake: FakeHRMS) -> None:
    # Sat 5 Dec + 2 working days → Sat 5, (Sun skipped), Mon 7
    v = validate_leave(LeaveArgs(leave_type="sick", start_date="parso", num_days=2), **await _ctx(fake, "priya"))
    assert v.verdict == Verdict.OK and v.end == dt.date(2026, 12, 7) and v.days == 2


async def test_insufficient_balance_offers_alternatives(fake: FakeHRMS) -> None:
    v = validate_leave(LeaveArgs(leave_type="casual", start_date="kal", num_days=2), **await _ctx(fake, "ravi"))
    assert v.verdict == Verdict.OUT_OF_POLICY and v.reasons == ["INSUFFICIENT_BALANCE"]
    assert any("half day" in a for a in v.alternatives)
    assert any("Sick Leave" in a for a in v.alternatives)


async def test_blackout(fake: FakeHRMS) -> None:
    v = validate_leave(LeaveArgs(leave_type="casual", start_date="2026-12-15"), **await _ctx(fake, "suresh"))
    assert v.verdict == Verdict.OUT_OF_POLICY and v.reasons == ["BLACKOUT_PERIOD"]
    assert "stock audit" in v.message
    assert any("17 December" in a for a in v.alternatives)


async def test_duplicate_and_overlap(fake: FakeHRMS) -> None:
    ctx = await _ctx(fake, "priya")
    dup = validate_leave(LeaveArgs(leave_type="casual", start_date="2026-12-11"), **ctx)
    assert dup.reasons == ["DUPLICATE_REQUEST"]
    ov = validate_leave(LeaveArgs(leave_type="sick", start_date="2026-12-10", end_date="2026-12-12"), **ctx)
    assert ov.reasons == ["OVERLAPPING_REQUEST"]


async def test_not_eligible(fake: FakeHRMS) -> None:
    v = validate_leave(LeaveArgs(leave_type="earned", start_date="monday"), **await _ctx(fake, "suresh"))
    assert v.verdict == Verdict.OUT_OF_POLICY and v.reasons == ["NOT_ELIGIBLE"]
    assert "probation" in v.message


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (LeaveArgs(leave_type=None, start_date="repu"), "LEAVE_TYPE_REQUIRED"),
        (LeaveArgs(leave_type="maternity", start_date="repu"), "LEAVE_TYPE_UNKNOWN"),
        (LeaveArgs(leave_type="casual", start_date="sometime soon"), "DATE_UNCLEAR"),
        (LeaveArgs(leave_type="casual"), "DATE_REQUIRED"),
        (LeaveArgs(leave_type="casual", start_date="repu", half_day=True), "HALF_DAY_PERIOD_REQUIRED"),
        (LeaveArgs(leave_type="casual", start_date="2026-12-10", end_date="2026-12-08"), "INVALID_RANGE"),
    ],
)
async def test_clarifications(fake: FakeHRMS, args: LeaveArgs, code: str) -> None:
    v = validate_leave(args, **await _ctx(fake, "priya"))
    assert v.verdict == Verdict.NEEDS_CLARIFICATION and v.reasons == [code]


async def test_past_dates_only_for_recent_sick_leave(fake: FakeHRMS) -> None:
    ctx = await _ctx(fake, "priya")
    assert validate_leave(LeaveArgs(leave_type="casual", start_date="ninna"), **ctx).reasons == ["PAST_DATE"]
    assert validate_leave(LeaveArgs(leave_type="sick", start_date="ninna"), **ctx).verdict == Verdict.OK
    assert validate_leave(LeaveArgs(leave_type="sick", start_date="2026-11-20"), **ctx).reasons == ["PAST_DATE"]


async def test_half_day_rules(fake: FakeHRMS) -> None:
    ctx = await _ctx(fake, "ravi")
    ok = validate_leave(LeaveArgs(leave_type="casual", start_date="repu", half_day=True,
                                  half_day_period="morning"), **ctx)
    assert ok.verdict == Verdict.OK and ok.days == 0.5 and "half a day (morning)" in ok.readback
    no = validate_leave(LeaveArgs(leave_type="earned", start_date="repu", half_day=True,
                                  half_day_period="first_half"), **ctx)
    assert no.reasons == ["HALF_DAY_NOT_ALLOWED"]


async def test_weekly_off_only(fake: FakeHRMS) -> None:
    v = validate_leave(LeaveArgs(leave_type="casual", start_date="sunday"), **await _ctx(fake, "priya"))
    assert v.reasons == ["NO_WORKING_DAYS"]


def test_match_leave_type_aliases() -> None:
    types_ = list(FakeHRMS.LEAVE_TYPES)
    assert match_leave_type("bimari", types_)[0].code == "SL"  # type: ignore[union-attr]
    assert match_leave_type("CL", types_)[0].code == "CL"  # type: ignore[union-attr]
    assert match_leave_type("ज्वर", types_)[0] is None
