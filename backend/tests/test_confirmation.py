"""Confirmation state machine: no write without read-back + later affirmative, TTL, corrections, idempotency."""

import asyncio

import pytest

from app.agent.confirmation import ActionKind, PendingActionStore, PendingStatus, RejectReason
from app.agent.language import Confirmation
from app.agent.turns import TurnTracker


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def turns(clock: Clock) -> TurnTracker:
    return TurnTracker(clock=clock)


@pytest.fixture
def store(turns: TurnTracker, clock: Clock) -> PendingActionStore:
    return PendingActionStore("sess1", "u1", turns, ttl_s=90, clock=clock)


def _prepare(store: PendingActionStore, turns: TurnTracker, clock: Clock):
    turns.user_text("repu casual leave kavali")
    clock.t += 1
    a = store.create(ActionKind.LEAVE_REQUEST, {"x": 1}, "Casual Leave on Friday. Shall I go ahead?", {})
    return a


def _speak_readback(turns: TurnTracker, clock: Clock) -> None:
    clock.t += 3
    turns.model_text("Casual Leave on Friday. Shall I go ahead?")
    turns.model_turn_complete()


async def auth(store: PendingActionStore, pid: str):
    return await store.authorize(pid, session_id="sess1", user_hash="u1")


async def test_happy_path(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    clock.t += 1
    turns.user_text("avunu")
    res = await auth(store, a.id)
    assert res.ok


async def test_confirm_in_same_turn_as_prepare_is_refused(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    res = await auth(store, a.id)
    assert not res.ok and res.reason == RejectReason.READBACK_NOT_DELIVERED


async def test_no_user_turn_after_readback(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    res = await auth(store, a.id)
    assert res.reason == RejectReason.NO_USER_CONFIRMATION_YET


async def test_affirmative_before_readback_does_not_count(store, turns, clock) -> None:
    turns.user_text("yes apply casual leave tomorrow")  # "yes" in the original request
    clock.t += 1
    a = store.create(ActionKind.LEAVE_REQUEST, {}, "rb", {})
    _speak_readback(turns, clock)
    res = await auth(store, a.id)
    assert res.reason == RejectReason.NO_USER_CONFIRMATION_YET


async def test_denial_cancels(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("vaddu")
    res = await auth(store, a.id)
    assert res.reason == RejectReason.USER_DECLINED and a.status == PendingStatus.CANCELLED


async def test_correction_cancels_and_new_prepare_supersedes(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("no, Thursday not Friday")
    res = await auth(store, a.id)
    assert res.reason == RejectReason.USER_CORRECTION and a.status == PendingStatus.CANCELLED
    b = store.create(ActionKind.LEAVE_REQUEST, {}, "Thursday rb", {})
    _speak_readback(turns, clock)
    turns.user_text("haan")
    assert (await auth(store, b.id)).ok
    assert (await auth(store, a.id)).reason == RejectReason.NOT_PENDING


async def test_new_prepare_supersedes_awaiting(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    b = store.create(ActionKind.LEAVE_REQUEST, {}, "rb2", {})
    assert a.status == PendingStatus.SUPERSEDED and store.awaiting() is b


async def test_unclear_keeps_pending(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("hmm")
    res = await auth(store, a.id)
    assert res.reason == RejectReason.AFFIRMATION_UNCLEAR and a.status == PendingStatus.AWAITING_CONFIRMATION


async def test_ttl_expiry(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("yes")
    clock.t += 91
    res = await auth(store, a.id)
    assert res.reason == RejectReason.EXPIRED and a.status == PendingStatus.EXPIRED


async def test_wrong_session_or_user(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("yes")
    assert (await store.authorize(a.id, session_id="other", user_hash="u1")).reason == RejectReason.WRONG_SESSION
    assert (await store.authorize(a.id, session_id="sess1", user_hash="u2")).reason == RejectReason.WRONG_SESSION


async def test_unknown_id_falls_back_to_single_awaiting(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("ok")
    res = await auth(store, "pa_hallucinated")
    assert res.ok and res.action is a


async def test_idempotent_execution_and_replay(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("yes")
    calls = 0

    async def runner(_):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return {"status": "done", "hrms_ref": "LR1"}

    res = await auth(store, a.id)
    out = await asyncio.gather(store.execute(res, runner), store.execute(res, runner))
    assert calls == 1
    assert out[0]["hrms_ref"] == "LR1" and out[1].get("replayed")
    again = await auth(store, a.id)
    assert again.ok and again.replay


async def test_retryable_failure_keeps_key_and_needs_fresh_yes(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_text("yes")
    key = a.idempotency_key

    async def boom(_):
        raise ConnectionError

    res = await auth(store, a.id)
    with pytest.raises(ConnectionError):
        await store.execute(res, boom, retryable=(ConnectionError,))
    assert a.status == PendingStatus.AWAITING_CONFIRMATION and a.idempotency_key == key
    # the same "yes" cannot authorize a second attempt
    assert (await auth(store, a.id)).reason == RejectReason.NO_USER_CONFIRMATION_YET
    turns.model_text("Shall I try again?")
    turns.model_turn_complete()
    turns.user_text("haan")
    assert (await auth(store, a.id)).ok


async def test_tap_confirm_counts_as_affirmative(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    _speak_readback(turns, clock)
    turns.user_tap(Confirmation.AFFIRM)
    assert (await auth(store, a.id)).ok


async def test_barge_in_during_readback(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    # read-back audio starts, user barges in after 1 s → not delivered
    turns.model_audio()
    clock.t += 1
    turns.model_interrupted()
    turns.user_transcript("haan haan", finished=True)
    assert (await auth(store, a.id)).reason == RejectReason.READBACK_NOT_DELIVERED


async def test_barge_in_late_in_readback_counts(store, turns, clock) -> None:
    a = _prepare(store, turns, clock)
    turns.model_audio()
    clock.t += 4  # date and type already heard
    turns.model_interrupted()
    turns.user_transcript("haan", finished=True)
    assert (await auth(store, a.id)).ok


async def test_late_input_fragment_joins_previous_turn(turns, clock) -> None:
    turns.user_transcript("yes I want leave ")
    turns.model_activity()  # model starts answering, user turn closes
    clock.t += 0.5
    t = turns.user_transcript("tomorrow")  # late fragment of the same utterance
    assert t.seq == 1 and "tomorrow" in t.text
