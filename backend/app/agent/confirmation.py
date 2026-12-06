"""Two-phase write protocol: prepare, then read back, then the user says yes, then execute.

This is enforced **server-side**. The prompt asks the model to confirm before writing, but the
real guarantee is here. :meth:`PendingActionStore.authorize` refuses to execute unless all of
these hold:

1. The pending action belongs to this session and user.
2. It is still awaiting confirmation and is not expired (TTL, 90 s by default).
3. The read-back turn was actually delivered (the model turn completed, or was barged into only
   after enough audio had played).
4. A user turn **started after** the read-back was delivered, and that turn is the latest one.
5. That turn is classified as an affirmative. A refusal cancels the action. A correction cancels
   it too, so the model must prepare a new one. Anything unclear keeps it pending and the agent asks again.
   Classification is the deterministic word rules first; only a reply they cannot place goes to the
   isolated reply classifier (:mod:`app.agent.reply_classifier`), which fails closed to "unclear".
   Who decided (rules, model or tap) is recorded on the action for the audit trail.

Execution is idempotent: each action has an idempotency key that is sent to the HRMS, and a
second confirm for an executed action replays the stored result instead of writing again.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.agent.language import Confirmation
from app.agent.reply_classifier import ClassifierOutcome, ReplyClassifier, classify_with_trace, minimise_summary
from app.agent.turns import TurnSource, TurnTracker, UserTurn


class ActionKind(StrEnum):
    CHECK_IN = "check_in"
    CHECK_OUT = "check_out"
    LEAVE_REQUEST = "leave_request"
    APPROVE_LEAVE = "approve_leave"
    REJECT_LEAVE = "reject_leave"
    CANCEL_LEAVE = "cancel_leave"


class PendingStatus(StrEnum):
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    EXECUTING = "executing"
    EXECUTED = "executed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"


class RejectReason(StrEnum):
    NOT_FOUND = "NOT_FOUND"
    WRONG_SESSION = "WRONG_SESSION"
    EXPIRED = "EXPIRED"
    NOT_PENDING = "NOT_PENDING"
    READBACK_NOT_DELIVERED = "READBACK_NOT_DELIVERED"
    NO_USER_CONFIRMATION_YET = "NO_USER_CONFIRMATION_YET"
    USER_DECLINED = "USER_DECLINED"
    USER_CORRECTION = "USER_CORRECTION"
    AFFIRMATION_UNCLEAR = "AFFIRMATION_UNCLEAR"
    IN_PROGRESS = "IN_PROGRESS"


# What the agent should say for each refusal. The model rephrases it in the user's language.
REJECT_GUIDANCE: dict[RejectReason, str] = {
    RejectReason.NOT_FOUND: "There is nothing waiting for confirmation. Prepare the action again.",
    RejectReason.WRONG_SESSION: "That action does not belong to this user.",
    RejectReason.EXPIRED: "The confirmation timed out. Read the details back again and ask once more.",
    RejectReason.NOT_PENDING: "This action is no longer waiting for confirmation.",
    RejectReason.READBACK_NOT_DELIVERED: (
        "The user has not heard the full read-back yet. Speak the read-back and ask 'Shall I go ahead?'"
    ),
    RejectReason.NO_USER_CONFIRMATION_YET: (
        "The user has not answered the read-back yet. Ask 'Shall I go ahead?' and wait for their reply."
    ),
    RejectReason.USER_DECLINED: "The user said no. The action is cancelled. Ask what they would like instead.",
    RejectReason.USER_CORRECTION: (
        "The user corrected something. The old action is cancelled. Prepare a new one with the corrected details."
    ),
    RejectReason.AFFIRMATION_UNCLEAR: (
        "The reply was not recognised as a yes or a no. In one short sentence in the user's language, ask "
        "'Shall I submit it?' and add that they can also tap Confirm on the screen. Do not repeat the details."
    ),
    RejectReason.IN_PROGRESS: "This action is already being submitted. Wait a moment.",
}


@dataclass
class PendingAction:
    id: str
    session_id: str
    user_hash: str
    kind: ActionKind
    payload: dict[str, Any]
    readback: str
    card: dict[str, Any]
    created_at: float
    expires_at: float
    prepared_at_user_seq: int
    readback_model_seq: int
    idempotency_key: str
    status: PendingStatus = PendingStatus.AWAITING_CONFIRMATION
    result: dict[str, Any] | None = None
    error: str | None = None
    executed_at: float | None = None
    consumed_user_seq: int = 0  # a user "yes" authorizes at most one execution attempt
    confirmed_by: str | None = None  # rules | model | tap: who judged the user's reply to be a yes
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def public(self) -> dict[str, Any]:
        """What the UI and the model are allowed to see (no internal keys)."""
        return {
            "pending_action_id": self.id,
            "kind": self.kind.value,
            "status": self.status.value,
            "readback": self.readback,
            "card": self.card,
            "expires_in_s": max(0, round(self.expires_at - time.monotonic())),
        }


@dataclass(frozen=True)
class Authorization:
    ok: bool
    reason: RejectReason | None = None
    action: PendingAction | None = None
    replay: bool = False
    decided_by: str | None = None  # rules | model | tap (None when no reply was classified)
    classifier: ClassifierOutcome | None = None  # set when the reply classifier was consulted

    @property
    def guidance(self) -> str:
        return REJECT_GUIDANCE[self.reason] if self.reason else ""


class PendingActionStore:
    """Per-session store with at most one action awaiting confirmation at a time."""

    WAIT_FOR_TRANSCRIPT_S = 0.8  # input transcripts can arrive slightly after the model's tool call

    def __init__(
        self,
        session_id: str,
        user_hash: str,
        turns: TurnTracker,
        *,
        ttl_s: float = 90.0,
        clock: Callable[[], float] = time.monotonic,
        classifier: ReplyClassifier | None = None,
    ) -> None:
        self.session_id = session_id
        self.user_hash = user_hash
        self.turns = turns
        self.ttl_s = ttl_s
        self._clock = clock
        self.classifier = classifier
        self._actions: dict[str, PendingAction] = {}
        self.history: list[PendingAction] = []
        # Reply classifications started early (as soon as the transcript is final), keyed by user turn seq.
        self._model_verdicts: dict[int, tuple[str, asyncio.Task[ClassifierOutcome]]] = {}

    # ---------------------------------------------------------------- prepare
    def create(self, kind: ActionKind, payload: dict[str, Any], readback: str, card: dict[str, Any]) -> PendingAction:
        superseded = self.awaiting()
        if superseded is not None:
            superseded.status = PendingStatus.SUPERSEDED
        model_turn = self.turns.model_activity()
        now = self._clock()
        action = PendingAction(
            id=f"pa_{secrets.token_hex(5)}",
            session_id=self.session_id,
            user_hash=self.user_hash,
            kind=kind,
            payload=payload,
            readback=readback,
            card=card,
            created_at=now,
            expires_at=now + self.ttl_s,
            prepared_at_user_seq=self.turns.current_user_seq,
            readback_model_seq=model_turn.seq,
            idempotency_key=f"vhr-{self.session_id[:8]}-{secrets.token_hex(8)}",
        )
        self._actions[action.id] = action
        self.history.append(action)
        return action

    def get(self, action_id: str) -> PendingAction | None:
        return self._actions.get(action_id)

    def awaiting(self) -> PendingAction | None:
        for a in reversed(self.history):
            if a.status == PendingStatus.AWAITING_CONFIRMATION:
                if self._clock() >= a.expires_at:
                    a.status = PendingStatus.EXPIRED
                    continue
                return a
        return None

    def last_executed(self, kinds: tuple[ActionKind, ...] | None = None) -> PendingAction | None:
        for a in reversed(self.history):
            if a.status == PendingStatus.EXECUTED and (kinds is None or a.kind in kinds):
                return a
        return None

    def cancel(self, action_id: str) -> PendingAction | None:
        a = self._actions.get(action_id)
        if a and a.status == PendingStatus.AWAITING_CONFIRMATION:
            a.status = PendingStatus.CANCELLED
        return a

    def cancel_all(self) -> list[PendingAction]:
        out = []
        for a in self.history:
            if a.status == PendingStatus.AWAITING_CONFIRMATION:
                a.status = PendingStatus.CANCELLED
                out.append(a)
        return out

    # -------------------------------------------------------------- authorize
    async def authorize(self, action_id: str, *, session_id: str, user_hash: str) -> Authorization:
        a = self._actions.get(action_id)
        if a is None:
            # The model may hallucinate an id. Fall back to the single awaiting action, if any.
            a = self.awaiting()
            if a is None:
                return Authorization(False, RejectReason.NOT_FOUND)
        if a.session_id != session_id or a.user_hash != user_hash:
            return Authorization(False, RejectReason.WRONG_SESSION)
        if a.status == PendingStatus.EXECUTED:
            return Authorization(True, action=a, replay=True)
        if a.status == PendingStatus.EXECUTING:
            return Authorization(False, RejectReason.IN_PROGRESS, a)
        if a.status != PendingStatus.AWAITING_CONFIRMATION:
            return Authorization(False, RejectReason.NOT_PENDING, a)
        if self._clock() >= a.expires_at:
            a.status = PendingStatus.EXPIRED
            return Authorization(False, RejectReason.EXPIRED, a)

        readback_turn = self.turns.model_turn(a.readback_model_seq)
        delivered_at = readback_turn.delivered_at() if readback_turn else None
        if delivered_at is None:
            # The read-back may have been spoken in a later model turn (e.g. the tool result arrived after
            # the model had already yielded). Accept the first completed model turn after the prepare.
            later = [t for t in self.turns.model_turns if t.seq > a.readback_model_seq and t.delivered_at()]
            delivered_at = later[0].delivered_at() if later else None
        if delivered_at is None:
            return Authorization(False, RejectReason.READBACK_NOT_DELIVERED, a)

        candidates = [
            t for t in self.turns.user_turns_after(a.prepared_at_user_seq)
            if t.seq > a.consumed_user_seq
            and (t.started_at >= delivered_at - 0.25 or (readback_turn and readback_turn.first_audio_at
                                                       and t.started_at >= readback_turn.first_audio_at
                                                       and readback_turn.interrupted))
        ]
        if not candidates:
            return Authorization(False, RejectReason.NO_USER_CONFIRMATION_YET, a)
        latest = candidates[-1]
        if not latest.text.strip() and latest.tap_intent is None:
            try:
                await asyncio.wait_for(latest.text_ready.wait(), timeout=self.WAIT_FOR_TRANSCRIPT_S)
            except TimeoutError:
                pass
        verdict = latest.confirmation()
        decided_by = "tap" if latest.tap_intent is not None else "rules"
        outcome: ClassifierOutcome | None = None
        if verdict == Confirmation.UNCLEAR and self._should_ask_model(latest):
            outcome = await self._model_verdict(a, latest)
            verdict, decided_by = outcome.verdict, "model"
        if verdict == Confirmation.AFFIRM:
            a.consumed_user_seq = latest.seq
            a.confirmed_by = decided_by
            return Authorization(True, action=a, decided_by=decided_by, classifier=outcome)
        if verdict == Confirmation.DENY:
            a.status = PendingStatus.CANCELLED
            return Authorization(False, RejectReason.USER_DECLINED, a, decided_by=decided_by, classifier=outcome)
        if verdict == Confirmation.CORRECTION:
            a.status = PendingStatus.CANCELLED
            return Authorization(False, RejectReason.USER_CORRECTION, a, decided_by=decided_by, classifier=outcome)
        return Authorization(False, RejectReason.AFFIRMATION_UNCLEAR, a, decided_by=decided_by, classifier=outcome)

    # ------------------------------------------------------ reply classifier
    def _should_ask_model(self, turn: UserTurn) -> bool:
        return (self.classifier is not None and turn.tap_intent is None and turn.source != TurnSource.TAP
                and bool(turn.text.strip()))

    def prefetch(self, turn: UserTurn) -> None:
        """Start classifying a reply the rules cannot place as soon as its transcript is final.

        The voice model takes a few hundred milliseconds to decide to call ``confirm_pending_action``;
        starting now hides most of the classifier's latency. Nothing is decided here: ``authorize``
        still runs every check and only then uses the result.
        """
        a = self.awaiting()
        if a is None or not self._should_ask_model(turn) or turn.seq <= a.prepared_at_user_seq:
            return
        if turn.confirmation() != Confirmation.UNCLEAR:
            return
        self._start(a, turn)

    def _start(self, a: PendingAction, turn: UserTurn) -> asyncio.Task[ClassifierOutcome]:
        cached = self._model_verdicts.get(turn.seq)
        if cached is not None and cached[0] == turn.text:
            return cached[1]
        assert self.classifier is not None
        summary = minimise_summary(a.readback, names=[a.payload.get("employee_name")],
                                   free_text=[a.payload.get("reason")])
        task = asyncio.create_task(classify_with_trace(self.classifier, action_summary=summary, reply=turn.text),
                                   name=f"confirm-classify-{self.session_id}-{turn.seq}")
        for seq in [s for s in self._model_verdicts if s < turn.seq]:
            del self._model_verdicts[seq]
        self._model_verdicts[turn.seq] = (turn.text, task)
        return task

    async def _model_verdict(self, a: PendingAction, turn: UserTurn) -> ClassifierOutcome:
        return await asyncio.shield(self._start(a, turn))

    def close(self) -> None:
        """Cancel classifications still in flight (session ended)."""
        for _, task in self._model_verdicts.values():
            task.cancel()
        self._model_verdicts.clear()

    # ---------------------------------------------------------------- execute
    async def execute(
        self,
        auth: Authorization,
        runner: Callable[[PendingAction], Awaitable[dict[str, Any]]],
        *,
        retryable: tuple[type[BaseException], ...] = (),
    ) -> dict[str, Any]:
        """Run ``runner`` exactly once for an authorized action. Concurrent or repeated calls replay the result.

        If ``runner`` raises one of ``retryable`` (e.g. HRMS unreachable), the action goes back to awaiting
        confirmation with the **same idempotency key**. A retry after a fresh "yes" therefore can never
        create a duplicate in the HRMS.
        """
        assert auth.ok and auth.action is not None
        a = auth.action
        async with a.lock:
            if a.status == PendingStatus.EXECUTED and a.result is not None:
                return {**a.result, "replayed": True}
            if a.status != PendingStatus.AWAITING_CONFIRMATION:
                raise RuntimeError(f"action {a.id} is {a.status}")
            a.status = PendingStatus.EXECUTING
            try:
                result = await runner(a)
            except retryable:
                a.status = PendingStatus.AWAITING_CONFIRMATION
                a.expires_at = self._clock() + self.ttl_s
                raise
            except Exception as exc:
                a.status = PendingStatus.FAILED
                a.error = type(exc).__name__
                raise
            a.status = PendingStatus.EXECUTED
            a.result = result
            a.executed_at = self._clock()
            return result
