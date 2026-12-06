"""The reply classifier behind the yes/no rules: when it is asked, what it sees, and that it fails closed."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.agent.confirmation import ActionKind, PendingActionStore, PendingStatus, RejectReason
from app.agent.language import Confirmation
from app.agent.reply_classifier import (
    MAX_REPLY_CHARS,
    GeminiReplyClassifier,
    minimise_summary,
    parse_verdict,
)
from app.agent.turns import TurnTracker
from tests.test_confirmation import Clock

READBACK = "Approve Ravi Kumar's Sick Leave for Friday 11 December with reason: fever. Shall I go ahead?"


class FakeClassifier:
    def __init__(self, verdict: Confirmation = Confirmation.AFFIRM, delay: float = 0.0) -> None:
        self.verdict = verdict
        self.delay = delay
        self.calls: list[dict[str, str]] = []

    async def classify(self, *, action_summary: str, reply: str) -> Confirmation:
        self.calls.append({"action_summary": action_summary, "reply": reply})
        await asyncio.sleep(self.delay)
        return self.verdict


def _setup(classifier: Any, clock: Clock | None = None):
    clock = clock or Clock()
    turns = TurnTracker(clock=clock)
    store = PendingActionStore("sess1", "u1", turns, ttl_s=90, clock=clock, classifier=classifier)
    turns.user_text("Ravi ki leave approve karo")
    clock.t += 1
    a = store.create(ActionKind.APPROVE_LEAVE, {"employee_name": "Ravi Kumar", "reason": "fever"}, READBACK, {})
    clock.t += 3
    turns.model_text(READBACK)
    turns.model_turn_complete()
    clock.t += 1
    return store, turns, a


async def _auth(store: PendingActionStore, pid: str):
    return await store.authorize(pid, session_id="sess1", user_hash="u1")


async def test_reply_the_rules_cannot_place_goes_to_the_model() -> None:
    fake = FakeClassifier(Confirmation.AFFIRM)
    store, turns, a = _setup(fake)
    turns.user_text("bilkul bhai, kar daalo")  # "kar daalo" is not in the word lists, "bilkul" is: rules decide
    assert (await _auth(store, a.id)).decided_by == "rules" and not fake.calls

    store, turns, a = _setup(fake)
    turns.user_text("थोड़ा जल्दी डाल दीजिए उसे")  # "please put it in quickly": no listed word
    res = await _auth(store, a.id)
    assert res.ok and res.decided_by == "model" and a.confirmed_by == "model"
    assert len(fake.calls) == 1


async def test_a_no_the_rules_recognise_never_reaches_the_model() -> None:
    fake = FakeClassifier(Confirmation.AFFIRM)  # would say yes if asked
    store, turns, a = _setup(fake)
    turns.user_text("వద్దు")
    res = await _auth(store, a.id)
    assert res.reason == RejectReason.USER_DECLINED and res.decided_by == "rules" and not fake.calls
    assert a.status == PendingStatus.CANCELLED


async def test_taps_never_reach_the_model() -> None:
    fake = FakeClassifier(Confirmation.DENY)
    store, turns, a = _setup(fake)
    turns.user_tap(Confirmation.AFFIRM)
    res = await _auth(store, a.id)
    assert res.ok and res.decided_by == "tap" and not fake.calls


async def test_model_no_or_unclear_never_executes() -> None:
    for verdict, reason in ((Confirmation.DENY, RejectReason.USER_DECLINED),
                            (Confirmation.CORRECTION, RejectReason.USER_CORRECTION),
                            (Confirmation.UNCLEAR, RejectReason.AFFIRMATION_UNCLEAR)):
        store, turns, a = _setup(FakeClassifier(verdict))
        turns.user_text("hmm theek se samjha nahi")  # contains "nahi": rules say no
        assert (await _auth(store, a.id)).decided_by == "rules"
        store, turns, a = _setup(FakeClassifier(verdict))
        turns.user_text("उसे डाल दीजिए")
        res = await _auth(store, a.id)
        assert not res.ok and res.reason == reason and res.decided_by == "model"


async def test_the_model_sees_no_names_reasons_or_identifiers() -> None:
    fake = FakeClassifier()
    store, turns, a = _setup(fake)
    turns.user_text("उसे डाल दीजिए")
    await _auth(store, a.id)
    sent = fake.calls[0]["action_summary"] + fake.calls[0]["reply"]
    for secret in ("Ravi", "Kumar", "fever", "sess1", "u1", "Shall I go ahead"):
        assert secret not in sent
    assert "the employee" in sent and "the stated reason" in sent


async def test_prefetch_starts_early_and_authorize_reuses_it() -> None:
    fake = FakeClassifier(Confirmation.AFFIRM, delay=0.05)
    store, turns, a = _setup(fake)
    turn = turns.user_text("उसे डाल दीजिए")
    store.prefetch(turn)
    await asyncio.sleep(0.06)  # finished before the voice model asks
    res = await _auth(store, a.id)
    assert res.ok and len(fake.calls) == 1


async def test_prefetch_skips_replies_the_rules_already_decide() -> None:
    fake = FakeClassifier()
    store, turns, _ = _setup(fake)
    store.prefetch(turns.user_text("avunu"))
    await asyncio.sleep(0)
    assert not fake.calls


async def test_no_classifier_configured_keeps_rule_behaviour() -> None:
    store, turns, a = _setup(None)
    turns.user_text("उसे डाल दीजिए")
    res = await _auth(store, a.id)
    assert res.reason == RejectReason.AFFIRMATION_UNCLEAR and res.decided_by == "rules"


# ---------------------------------------------------------------- GeminiReplyClassifier
class _Resp:
    def __init__(self, text: str | None) -> None:
        self.text = text


class _Models:
    def __init__(self, behaviour: Any) -> None:
        self.behaviour = behaviour
        self.calls: list[dict[str, Any]] = []

    async def generate_content(self, **kw: Any) -> _Resp:
        self.calls.append(kw)
        b = self.behaviour.pop(0) if isinstance(self.behaviour, list) else self.behaviour
        if isinstance(b, tuple):  # (delay_s, text)
            await asyncio.sleep(b[0])
            return _Resp(b[1])
        if isinstance(b, BaseException):
            raise b
        if b == "hang":
            await asyncio.sleep(10)
        return _Resp(b)


class _Client:
    def __init__(self, behaviour: Any) -> None:
        self.aio = type("Aio", (), {})()
        self.aio.models = _Models(behaviour)


class _Provider:
    def __init__(self, client: _Client) -> None:
        self.client = client

    async def get(self) -> _Client:
        return self.client


def _gemini(behaviour: Any, **kw: Any) -> tuple[GeminiReplyClassifier, _Models]:
    client = _Client(behaviour)
    return GeminiReplyClassifier(_Provider(client), model="gemini-3.5-flash-lite", **kw), client.aio.models


@pytest.mark.parametrize(("text", "verdict"), [
    ('{"verdict": "yes"}', Confirmation.AFFIRM), ('{"verdict":"no"}', Confirmation.DENY),
    ('{"verdict": "change"}', Confirmation.CORRECTION), ('{"verdict": "unclear"}', Confirmation.UNCLEAR),
])
async def test_gemini_maps_schema_verdicts(text: str, verdict: Confirmation) -> None:
    c, models = _gemini(text)
    out = await c.classify_detailed(action_summary="Casual Leave on Friday", reply="ఎస్")
    assert out.verdict == verdict and out.error is None
    cfg = models.calls[0]["config"]
    assert cfg.temperature == 0 and cfg.response_mime_type == "application/json"
    assert cfg.labels == {"app": "voicehr", "purpose": "confirmation-check"}
    assert "ఎస్" in models.calls[0]["contents"]


@pytest.mark.parametrize("text", [None, "", "yes", '{"verdict": "YES"}', '{"verdict": "maybe"}', "[]",
                                  '{"answer": "yes"}'])
async def test_gemini_anything_unexpected_is_unclear(text: str | None) -> None:
    c, _ = _gemini(text)
    out = await c.classify_detailed(action_summary="x", reply="ఎస్")
    assert out.verdict == Confirmation.UNCLEAR and out.error == "bad_output"


async def test_gemini_errors_and_timeouts_fail_closed_and_open_the_circuit() -> None:
    c, models = _gemini(RuntimeError("503"), failure_threshold=2, cooldown_s=60)
    assert (await c.classify_detailed(action_summary="x", reply="ఎస్")).error == "RuntimeError"
    assert (await c.classify_detailed(action_summary="x", reply="ఎస్")).verdict == Confirmation.UNCLEAR
    assert c.circuit_open
    out = await c.classify_detailed(action_summary="x", reply="ఎస్")
    assert out.error == "circuit_open" and len(models.calls) == 2  # no call while open

    slow, _ = _gemini("hang", timeout_s=0.05)
    out = await slow.classify_detailed(action_summary="x", reply="ఎస్")
    assert out.verdict == Confirmation.UNCLEAR and out.error == "timeout"


async def test_gemini_does_not_send_long_or_empty_replies() -> None:
    c, models = _gemini('{"verdict": "yes"}')
    assert (await c.classify_detailed(action_summary="x", reply="a" * (MAX_REPLY_CHARS + 1))).error == "too_long"
    assert (await c.classify_detailed(action_summary="x", reply="   ")).error == "empty"
    assert not models.calls


def test_parse_verdict_is_strict() -> None:
    assert parse_verdict('{"verdict": "yes"}') == Confirmation.AFFIRM
    assert parse_verdict('{"verdict": "yes", "x": 1}') == Confirmation.AFFIRM
    assert parse_verdict("yes") is None and parse_verdict('"yes"') is None


def test_minimise_summary() -> None:
    out = minimise_summary(READBACK, names=["Ravi Kumar", None], free_text=["fever"])
    assert out == "Approve the employee's Sick Leave for Friday 11 December with reason: the stated reason."


async def test_a_slow_call_is_hedged_and_the_first_answer_wins() -> None:
    c, models = _gemini([(5.0, '{"verdict": "no"}'), (0.01, '{"verdict": "yes"}')], hedge_after_s=0.05, timeout_s=1)
    out = await c.classify_detailed(action_summary="x", reply="ఎస్")
    assert out.verdict == Confirmation.AFFIRM and out.hedged and out.ms < 900 and len(models.calls) == 2


async def test_a_fast_call_is_not_hedged() -> None:
    c, models = _gemini([(0.0, '{"verdict": "yes"}')], hedge_after_s=0.5)
    out = await c.classify_detailed(action_summary="x", reply="ఎస్")
    assert out.verdict == Confirmation.AFFIRM and not out.hedged and len(models.calls) == 1


async def test_hedged_failure_of_one_request_uses_the_other() -> None:
    c, _ = _gemini([(0.2, '{"verdict": "yes"}'), RuntimeError("429")], hedge_after_s=0.05, timeout_s=1)
    out = await c.classify_detailed(action_summary="x", reply="ఎస్")
    assert out.verdict == Confirmation.AFFIRM and out.error is None
