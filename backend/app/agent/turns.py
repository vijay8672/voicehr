"""Server-side turn tracking.

The confirmation state machine needs facts the model cannot fake: *when* the user spoke, *what*
they said (transcript), and whether the read-back turn was actually delivered. The voice gateway
and the text harness both feed this tracker. Tools only ever read from it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from app.agent.language import Confirmation, Lang, carry_language, classify_confirmation, detect_language


class TurnSource(StrEnum):
    VOICE = "voice"
    TEXT = "text"
    TAP = "tap"  # Confirm/Cancel buttons on the ConfirmationCard (accessibility, very noisy floors)


@dataclass
class UserTurn:
    seq: int
    source: TurnSource
    started_at: float
    text: str = ""
    lang: Lang = Lang.UNKNOWN
    lang_hint: str | None = None
    closed: bool = False
    closed_at: float | None = None
    tap_intent: Confirmation | None = None
    text_ready: asyncio.Event = field(default_factory=asyncio.Event)

    def confirmation(self) -> Confirmation:
        if self.tap_intent is not None:
            return self.tap_intent
        return classify_confirmation(self.text)


@dataclass
class ModelTurn:
    seq: int
    started_at: float
    after_user_seq: int
    completed: bool = False
    completed_at: float | None = None
    interrupted: bool = False
    interrupted_at: float | None = None
    text: str = ""
    first_audio_at: float | None = None

    def delivered_at(self, min_audio_before_barge_in_s: float = 3.0) -> float | None:
        """When the turn's content can be considered *heard* by the user, or ``None``.

        A completed turn counts as delivered when it completes. An interrupted turn counts only if at
        least ``min_audio_before_barge_in_s`` of audio played before the barge-in, which is enough for
        the read-back's date and type.
        """
        if self.interrupted:
            if self.first_audio_at is not None and self.interrupted_at is not None and (
                self.interrupted_at - self.first_audio_at >= min_audio_before_barge_in_s
            ):
                return self.interrupted_at
            return None
        if self.completed:
            return self.completed_at
        return None


class TurnTracker:
    """Keeps the order of user and model turns for one conversation."""

    # Input transcripts are not ordered relative to model output. A fragment that arrives this soon
    # after the model started answering still belongs to the user turn the model is answering.
    LATE_FRAGMENT_WINDOW_S = 1.5

    def __init__(self, clock: Callable[[], float] = time.monotonic, max_turns: int = 200) -> None:
        self._clock = clock
        self._max = max_turns
        self.user_turns: list[UserTurn] = []
        self.model_turns: list[ModelTurn] = []
        self._listeners: list[Callable[[ModelTurn], None]] = []

    # -------------------------------------------------------------- user side
    @property
    def current_user_seq(self) -> int:
        return self.user_turns[-1].seq if self.user_turns else 0

    @property
    def last_user_turn(self) -> UserTurn | None:
        return self.user_turns[-1] if self.user_turns else None

    def _open_user_turn(self, source: TurnSource) -> UserTurn:
        turn = UserTurn(seq=self.current_user_seq + 1, source=source, started_at=self._clock())
        self.user_turns.append(turn)
        if len(self.user_turns) > self._max:
            self.user_turns = self.user_turns[-self._max:]
        return turn

    def user_transcript(self, fragment: str, *, lang_hint: str | None = None, finished: bool = False) -> UserTurn:
        """Append a streamed input-transcription fragment. A new turn opens after a model turn."""
        last = self.last_user_turn
        now = self._clock()
        cur_model = self.current_model_turn
        late_fragment = (
            last is not None and last.closed and last.source == TurnSource.VOICE
            and cur_model is not None and not cur_model.interrupted
            and last.closed_at is not None and now - last.closed_at < self.LATE_FRAGMENT_WINDOW_S
        )
        if late_fragment:
            assert last is not None
        elif last is None or last.closed or last.source != TurnSource.VOICE:
            last = self._open_user_turn(TurnSource.VOICE)
        last.text = (last.text + fragment) if fragment else last.text
        if lang_hint:
            last.lang_hint = lang_hint
        last.lang = carry_language(detect_language(last.text, last.lang_hint), last.text, self._previous_lang(last))
        if last.text.strip():
            last.text_ready.set()
        if finished and not last.closed:
            last.closed = True
            last.closed_at = now
        return last

    def user_text(self, text: str) -> UserTurn:
        """A complete typed user turn (text mode or tests)."""
        turn = self._open_user_turn(TurnSource.TEXT)
        turn.text = text
        turn.lang = carry_language(detect_language(text), text, self._previous_lang(turn))
        turn.closed = True
        turn.closed_at = turn.started_at
        turn.text_ready.set()
        return turn

    def _previous_lang(self, turn: UserTurn) -> Lang | None:
        """The language of the latest earlier spoken or typed turn (taps carry none)."""
        for t in reversed(self.user_turns):
            if t is turn or t.source == TurnSource.TAP or t.lang == Lang.UNKNOWN:
                continue
            return t.lang
        return None

    def user_tap(self, intent: Confirmation) -> UserTurn:
        turn = self._open_user_turn(TurnSource.TAP)
        turn.tap_intent = intent
        turn.text = "[tapped Confirm]" if intent == Confirmation.AFFIRM else "[tapped Cancel]"
        turn.closed = True
        turn.closed_at = turn.started_at
        turn.text_ready.set()
        return turn

    def close_user_turn(self) -> None:
        if self.user_turns and not self.user_turns[-1].closed:
            self.user_turns[-1].closed = True
            self.user_turns[-1].closed_at = self._clock()

    # ------------------------------------------------------------- model side
    @property
    def current_model_turn(self) -> ModelTurn | None:
        if self.model_turns and not self.model_turns[-1].completed:
            return self.model_turns[-1]
        return None

    def model_activity(self) -> ModelTurn:
        """The model produced output (audio, text or a tool call). That closes any open user turn."""
        cur = self.current_model_turn
        if cur is None:
            self.close_user_turn()
            cur = ModelTurn(seq=len(self.model_turns) + 1, started_at=self._clock(),
                            after_user_seq=self.current_user_seq)
            self.model_turns.append(cur)
            if len(self.model_turns) > self._max:
                self.model_turns = self.model_turns[-self._max:]
        return cur

    def model_text(self, fragment: str) -> None:
        self.model_activity().text += fragment

    def model_audio(self) -> ModelTurn:
        cur = self.model_activity()
        if cur.first_audio_at is None:
            cur.first_audio_at = self._clock()
        return cur

    def model_interrupted(self) -> None:
        cur = self.current_model_turn
        if cur is not None and not cur.interrupted:
            cur.interrupted = True
            cur.interrupted_at = self._clock()

    def model_turn(self, seq: int) -> ModelTurn | None:
        return next((t for t in reversed(self.model_turns) if t.seq == seq), None)

    def model_turn_complete(self) -> ModelTurn | None:
        cur = self.current_model_turn
        if cur is None:
            return None
        cur.completed = True
        cur.completed_at = self._clock()
        for fn in list(self._listeners):
            fn(cur)
        return cur

    def on_model_turn_complete(self, fn: Callable[[ModelTurn], None]) -> None:
        self._listeners.append(fn)

    def user_turns_after(self, seq: int) -> list[UserTurn]:
        return [t for t in self.user_turns if t.seq > seq]
