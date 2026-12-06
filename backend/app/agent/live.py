"""Bridge between one browser voice session and Gemini Live (native audio-to-audio) on Vertex AI.

* Uses ``google-genai`` ``client.aio.live.connect`` against Vertex AI in ``GEMINI_LOCATION``.
  The model is ``gemini-3.8-live`` (GA) by default; see ARCHITECTURE.md for why we use the SDK
  rather than ADK ``run_live``.
* Audio: the browser sends PCM16 16 kHz mono in 20 ms frames, and receives model PCM16 24 kHz.
* Barge-in: server VAD (``START_OF_ACTIVITY_INTERRUPTS``) sends ``interrupted``, and we tell the client
  to flush its playback buffer immediately.
* Session limits: ``go_away`` arrives about 60 s before the ~10 min connection limit. We reconnect with the
  latest resumption handle, and the browser socket stays open. If resumption fails, we start a fresh
  session seeded with a short transcript summary. Pending actions live server-side and survive both.
* Latency: time-to-first-audio = first model audio byte − end of user speech. End of speech is the
  last voiced input frame (adaptive energy gate), or the server VAD end signal when one is available.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import functools
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from google import genai
from google.genai import types
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from app.agent.language import LANG_LABELS, Confirmation
from app.agent.prompts import GREETING_CUE, PROMPT_VERSION, build_system_instruction
from app.agent.session import ConversationSession
from app.agent.tools import function_declarations
from app.config import Settings
from app.core.gcp_auth import GcpCredentials
from app.observability.events import timeline_step
from app.observability.tracing import tracer

log = structlog.get_logger(__name__)

INPUT_RATE = 16000
OUTPUT_RATE = 24000
INPUT_MIME = f"audio/pcm;rate={INPUT_RATE}"
# Mic frames waiting to go to Gemini (20 ms each). If Gemini's socket stalls, the oldest are dropped: stale
# speech delivered late would be answered out of turn.
MAX_PENDING_FRAMES = 25  # 500 ms

SendJson = Callable[[dict[str, Any]], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]


class EnergyGate:
    """Adaptive end-of-speech detector, used only for latency measurement (Gemini's VAD drives turns)."""

    def __init__(self) -> None:
        self.noise_floor = 300.0
        self.last_voiced_at: float | None = None

    def feed(self, pcm16: bytes, now: float) -> None:
        if len(pcm16) < 2:
            return
        samples = array.array("h")
        samples.frombytes(pcm16[: len(pcm16) - (len(pcm16) % 2)])
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0
        threshold = max(600.0, self.noise_floor * 2.5)
        if rms > threshold:
            self.last_voiced_at = now
        else:  # slowly track the background noise level (factory hum, fans)
            self.noise_floor = 0.95 * self.noise_floor + 0.05 * rms


def build_live_config(settings: Settings, conv: ConversationSession, *, resume_handle: str | None,
                      history_summary: str | None = None) -> types.LiveConnectConfig:
    prof = conv.auth.profile
    system = build_system_instruction(
        first_name=prof.first_name, is_manager=conv.ctx.is_manager,
        preferred_language=prof.preferred_language, now_ist=conv.deps.now(),
    )
    if history_summary:
        system += f"\nCONVERSATION SO FAR (resumed after a reconnect):\n{history_summary}\n"
    sens = {"LOW": (types.StartSensitivity.START_SENSITIVITY_LOW, types.EndSensitivity.END_SENSITIVITY_LOW),
            "HIGH": (types.StartSensitivity.START_SENSITIVITY_HIGH, types.EndSensitivity.END_SENSITIVITY_HIGH)}
    cfg: dict[str, Any] = {
        "response_modalities": [types.Modality.AUDIO],
        "system_instruction": types.Content(parts=[types.Part(text=system)]),
        "tools": [types.Tool(function_declarations=function_declarations(is_manager=conv.ctx.is_manager))],
        "speech_config": types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=settings.gemini_voice))
        ),
        "input_audio_transcription": types.AudioTranscriptionConfig(),
        "output_audio_transcription": types.AudioTranscriptionConfig(),
        "realtime_input_config": types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                disabled=False,
                start_of_speech_sensitivity=sens[settings.vad_start_sensitivity][0],
                end_of_speech_sensitivity=sens[settings.vad_end_sensitivity][1],
                prefix_padding_ms=settings.vad_prefix_padding_ms,
                silence_duration_ms=settings.vad_silence_duration_ms,
            ),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            turn_coverage=types.TurnCoverage.TURN_INCLUDES_ONLY_ACTIVITY,
        ),
        "context_window_compression": types.ContextWindowCompressionConfig(
            trigger_tokens=settings.context_trigger_tokens,
            sliding_window=types.SlidingWindow(target_tokens=settings.context_target_tokens),
        ),
    }
    if settings.live_session_resumption:
        cfg["session_resumption"] = types.SessionResumptionConfig(handle=resume_handle)
    if settings.live_explicit_vad_signal:
        cfg["explicit_vad_signal"] = True
    # Never infer the speaker's emotions: the EU AI Act (Art. 5(1)(f)) prohibits emotion recognition in
    # the workplace. 3.8-live does not support affective dialog; the explicit False keeps any model off.
    cfg["enable_affective_dialog"] = False
    return types.LiveConnectConfig(**cfg)


class LiveClientProvider:
    """One process-wide Gemini client on the shared credentials (see ``app.core.gcp_auth``).

    A fresh ``genai.Client`` per session would look up credentials on every connect, which with a local
    gcloud login runs the gcloud CLI (seconds on Windows) before Gemini is even dialled.
    """

    def __init__(self, settings: Settings, credentials: GcpCredentials | None = None) -> None:
        self._settings = settings
        self._credentials = credentials or GcpCredentials()
        self._client: genai.Client | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> genai.Client:
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    creds = await self._credentials.get()
                    self._client = genai.Client(vertexai=True, project=self._settings.google_cloud_project,
                                                location=self._settings.gemini_location, credentials=creds)
        return self._client

    def invalidate(self) -> None:
        """Drop the client after a credentials failure so the next session reloads them (e.g. after a re-login)."""
        self._client = None
        self._credentials.invalidate()

    async def warm(self) -> None:
        """Best effort at startup: a failure (no or expired credentials) is retried on the first session."""
        t = time.monotonic()
        try:
            await self.get()
            log.info("live.client_ready", ms=round((time.monotonic() - t) * 1000))
        except Exception as exc:  # noqa: BLE001
            log.warning("live.client_unavailable", error=type(exc).__name__, detail=str(exc)[:200])


@contextlib.asynccontextmanager
async def _entered(cm: Any, session: Any) -> Any:
    """Exit an already-entered async context manager (entered by hand so connect time can be traced)."""
    try:
        yield session
    except BaseException as exc:
        if not await cm.__aexit__(type(exc), exc, exc.__traceback__):
            raise
    else:
        await cm.__aexit__(None, None, None)


class _PlannedReconnect(Exception):
    """Raised to leave the receive loop after go_away; the resumption handle is kept."""


class LiveVoiceBridge:
    MAX_RECONNECTS = 5

    def __init__(self, conv: ConversationSession, settings: Settings, send_json: SendJson, send_bytes: SendBytes,
                 client: genai.Client | None = None, client_provider: LiveClientProvider | None = None) -> None:
        self.conv = conv
        self.settings = settings
        self._send_json = send_json
        self._send_bytes = send_bytes
        self._client = client
        self._client_provider = client_provider or LiveClientProvider(settings)
        self._session: Any = None
        self._session_ready = asyncio.Event()
        self._closed = asyncio.Event()
        self._reconnect_requested = asyncio.Event()
        self._resume_handle: str | None = None
        self._gate = EnergyGate()
        self._speech_end_at: float | None = None  # authoritative end (typed turn sent / server VAD EOS)
        self._last_transcript_at: float | None = None
        self._awaiting_first_audio = False
        self._tool_tasks: dict[str, asyncio.Task[None]] = {}
        self._turn_has_tools = False
        self._audio_out_bytes = 0
        self._send_lock = asyncio.Lock()
        self._greeted = False
        self._go_away_pending = False
        self._lang_counted: set[int] = set()
        self._audio_q: asyncio.Queue[bytes] = asyncio.Queue(MAX_PENDING_FRAMES)
        # Tracing: the open voice.turn span, and the last turn the user heard an answer to (for client latency).
        self._turn_span: Span | None = None
        self._answered_span: Span | None = None
        self._turn_audio_bytes = 0
        self._turn_awaits_transcript = False  # speech turn opened at start of speech, transcript not yet in

    # ---------------------------------------------------------------- inbound
    async def send_audio(self, pcm16: bytes) -> None:
        """Called by the WebSocket reader for every mic frame. Never waits on Gemini: frames are queued
        and a per-connection sender task forwards them, so control messages are never stuck behind audio."""
        now = time.monotonic()
        self._gate.feed(pcm16, now)
        self.conv.metrics.audio_in_s += len(pcm16) / (2 * INPUT_RATE)
        if not self._session_ready.is_set():
            return  # drop audio while (re)connecting; the user is told we are reconnecting
        if self._audio_q.full():
            self._audio_q.get_nowait()
            self.conv.metrics.audio_frames_dropped += 1
        self._audio_q.put_nowait(pcm16)

    async def _audio_sender(self, session: Any) -> None:
        while True:
            frame = await self._audio_q.get()
            try:
                await session.send_realtime_input(audio=types.Blob(data=frame, mime_type=INPUT_MIME))
            except Exception as exc:  # noqa: BLE001 - the receive loop sees the broken connection and reconnects
                log.info("live.audio_send_failed", session_id=self.conv.id, error=type(exc).__name__)
                return

    async def send_text(self, text: str) -> None:
        """Typed input from the UI (accessibility / very noisy floors). It counts as a user turn."""
        turn = self.conv.turns.user_text(text)
        self.conv.ctx.pending.prefetch(turn)
        self._begin_turn("text", turn.seq, turn.lang.value)
        self.conv.metrics.user_turns += 1
        await self._send_json({"type": "transcript", "role": "user", "text": text, "final": True,
                               "lang": turn.lang.value})
        await self._send_json({"type": "language", "code": turn.lang.value, "label": LANG_LABELS[turn.lang]})
        self._speech_end_at = time.monotonic()
        self._last_transcript_at = None
        self._awaiting_first_audio = True
        await self._session_ready.wait()
        await self._session.send_realtime_input(text=text)

    async def tap(self, confirm: bool) -> None:
        """ConfirmationCard buttons: recorded as a user turn, then forwarded to the model as text."""
        self.conv.turns.user_tap(Confirmation.AFFIRM if confirm else Confirmation.DENY)
        self.conv.metrics.user_turns += 1
        self._begin_turn("tap")
        await self._session_ready.wait()
        msg = "Yes, go ahead. [tapped Confirm]" if confirm else "No, cancel it. [tapped Cancel]"
        await self._send_json({"type": "transcript", "role": "user", "final": True,
                               "text": "Confirm (tapped)" if confirm else "Cancel (tapped)"})
        self._speech_end_at = time.monotonic()
        self._last_transcript_at = None
        self._awaiting_first_audio = True
        await self._session.send_realtime_input(text=msg)

    async def announce(self, system_text: str) -> None:
        if self._session_ready.is_set() and self.conv.turns.current_model_turn is None:
            with contextlib.suppress(Exception):
                await self._session.send_realtime_input(text=system_text)

    async def close(self) -> None:
        self._closed.set()
        self._end_turn("session_closed")

    # ---------------------------------------------------------------- tracing
    def _begin_turn(self, kind: str, seq: int | None = None, lang: str | None = None) -> None:
        """Open a ``voice.turn`` span (child of the session span). An open turn is closed as superseded."""
        self._end_turn("superseded")
        attrs: dict[str, Any] = {"voice.turn.kind": kind, "voice.session_id": self.conv.id}
        if seq is not None:
            attrs["voice.turn.seq"] = seq
        if lang:
            attrs["voice.lang"] = lang
        self._turn_span = tracer().start_span("voice.turn", attributes=attrs)
        self._turn_audio_bytes = 0
        self._turn_awaits_transcript = False

    def _end_turn(self, outcome: str) -> None:
        span, self._turn_span = self._turn_span, None
        if span is None:
            return
        span.set_attribute("voice.turn.outcome", outcome)
        span.set_attribute("voice.audio_out_ms", round(self._turn_audio_bytes / (2 * OUTPUT_RATE) * 1000))
        span.end()

    def record_client_latency(self, ms: float) -> None:
        """Browser-measured latency: end of the user's speech to the answer leaving the speaker."""
        if not 0 < ms < 30_000:
            return
        self.conv.metrics.client_ttfa_ms.append(ms)
        span = self._answered_span
        if span is None:
            return
        if span.is_recording():
            span.set_attribute("voice.client_ttfa_ms", round(ms))
        # Also as its own span ending now, so trace views show the perceived wait as a bar under the turn.
        now = time.time_ns()
        heard = tracer().start_span("voice.heard", context=trace.set_span_in_context(span),
                                    start_time=now - int(ms * 1e6), attributes={"voice.client_ttfa_ms": round(ms)})
        heard.end(end_time=now)

    # ------------------------------------------------------------------- run
    async def run(self) -> None:
        reconnects = 0
        summary: str | None = None
        sender: asyncio.Task[None] | None = None
        while not self._closed.is_set():
            config = build_live_config(self.settings, self.conv, resume_handle=self._resume_handle,
                                       history_summary=summary)
            try:
                client = self._client or await self._client_provider.get()
                t_connect = time.monotonic()
                connect_span = tracer().start_span("live.connect", attributes={
                    "gen_ai.system": "vertex_ai", "gen_ai.request.model": self.settings.gemini_live_model,
                    "cloud.region": self.settings.gemini_location, "live.resumed": bool(self._resume_handle),
                    "live.attempt": reconnects + 1})
                try:
                    cm = client.aio.live.connect(model=self.settings.gemini_live_model, config=config)
                    session = await cm.__aenter__()
                except BaseException as exc:
                    connect_span.record_exception(exc)
                    connect_span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                    connect_span.end()
                    raise
                connect_span.end()
                async with _entered(cm, session):
                    self._session = session
                    while not self._audio_q.empty():  # frames from before a reconnect are stale
                        self._audio_q.get_nowait()
                    sender = asyncio.create_task(self._audio_sender(session), name=f"audio-{self.conv.id}")
                    self._session_ready.set()
                    await self._send_json({"type": "status", "state": "listening"})
                    if reconnects:
                        self.conv.metrics.reconnects += 1
                        await self._send_json(timeline_step(f"reconn-{time.monotonic_ns()}", "system",
                                                            "Live session resumed", status="ok"))
                    log.info("live.connected", session_id=self.conv.id, model=self.settings.gemini_live_model,
                             location=self.settings.gemini_location, resumed=bool(self._resume_handle),
                             prompt_version=PROMPT_VERSION, connect_ms=round((time.monotonic() - t_connect) * 1000))
                    if not self._greeted:
                        self._greeted = True
                        await self._greet()
                    reconnects = 0
                    await self._receive_loop(session)
            except asyncio.CancelledError:
                raise
            except _PlannedReconnect:
                log.info("live.planned_reconnect", session_id=self.conv.id)
                if self._resume_handle is None:
                    summary = self.conv.transcript_summary()  # no resumption: carry the context ourselves
            except Exception as exc:  # noqa: BLE001
                log.warning("live.disconnected", session_id=self.conv.id, error=type(exc).__name__,
                            detail=str(exc)[:200])
                if type(exc).__name__ in ("RefreshError", "DefaultCredentialsError"):
                    self._client_provider.invalidate()
                if self._resume_handle is None or "1008" in str(exc) or "resum" in str(exc).lower():
                    # Resumption impossible or rejected (e.g. ADK#8258-style 1008): start fresh with a summary.
                    self._resume_handle = None
                    summary = self.conv.transcript_summary()
            finally:
                self._session_ready.clear()
                self._session = None
                if sender is not None:
                    sender.cancel()
                    sender = None
            if self._closed.is_set():
                break
            reconnects += 1
            if reconnects > self.MAX_RECONNECTS:
                await self._send_json({"type": "error", "code": "LIVE_UNAVAILABLE",
                                       "message": "Voice service is unavailable. Please try again."})
                break
            await self._send_json({"type": "status", "state": "reconnecting"})
            await asyncio.sleep(min(2.0, 0.25 * 2 ** (reconnects - 1)))

    async def _greet(self) -> None:
        self._begin_turn("greeting")
        prof = self.conv.auth.profile
        lang = {"te-IN": "Telugu", "hi-IN": "Hindi"}.get(prof.preferred_language or "", "English")
        await self._session.send_realtime_input(text=GREETING_CUE.format(first_name=prof.first_name, lang=lang))

    async def _receive_loop(self, session: Any) -> None:
        while not self._closed.is_set():
            got_any = False
            async for msg in session.receive():
                got_any = True
                await self._on_message(session, msg)
                if self._reconnect_requested.is_set():
                    self._reconnect_requested.clear()
                    raise _PlannedReconnect
                if self._closed.is_set():
                    return
            if not got_any:
                raise ConnectionResetError("live stream ended")

    async def _on_message(self, session: Any, msg: types.LiveServerMessage) -> None:
        conv = self.conv
        if msg.session_resumption_update is not None:
            u = msg.session_resumption_update
            if u.resumable and u.new_handle and self.settings.live_session_resumption:
                self._resume_handle = u.new_handle
        if msg.go_away is not None:
            log.info("live.go_away", session_id=conv.id, time_left=str(msg.go_away.time_left))
            # Reconnect at the next quiet moment (or now if nothing is in flight).
            if conv.turns.current_model_turn is None and not self._tool_tasks:
                self._reconnect_requested.set()
            else:
                self._go_away_pending = True
        speech_started = (
            (msg.voice_activity_detection_signal is not None
             and msg.voice_activity_detection_signal.vad_signal_type == types.VadSignalType.VAD_SIGNAL_TYPE_SOS)
            or (msg.voice_activity is not None
                and msg.voice_activity.voice_activity_type == types.VoiceActivityType.ACTIVITY_START))
        if speech_started and not self._turn_awaits_transcript:
            # The turn starts when the user starts talking (the transcript only arrives at the end).
            self._begin_turn("speech")
            self._turn_awaits_transcript = True
        if msg.voice_activity_detection_signal is not None:
            sig = msg.voice_activity_detection_signal.vad_signal_type
            if sig == types.VadSignalType.VAD_SIGNAL_TYPE_EOS:
                self._speech_end_at = time.monotonic()
                self._awaiting_first_audio = True
                if self._turn_span is not None:
                    self._turn_span.add_event("user_speech_end")
        if msg.voice_activity is not None and msg.voice_activity.voice_activity_type == types.VoiceActivityType.ACTIVITY_END:
            self._speech_end_at = time.monotonic()
            self._awaiting_first_audio = True
        if msg.usage_metadata is not None:
            conv.metrics.record_usage(msg.usage_metadata.prompt_token_count, msg.usage_metadata.response_token_count)

        sc = msg.server_content
        if sc is not None:
            if sc.input_transcription is not None and sc.input_transcription.text:
                await self._on_user_transcript(sc.input_transcription)
            if sc.interrupted:
                if self._turn_span is not None:
                    self._turn_span.add_event("interrupted")
                    self._turn_span.set_attribute("voice.interrupted", True)
                conv.turns.model_interrupted()
                conv.metrics.interruptions += 1
                await self._send_json({"type": "interrupted"})
                await self._send_json(timeline_step(f"barge-{time.monotonic_ns()}", "heard", "User interrupted",
                                                    status="ok", detail="playback flushed"))
            if sc.model_turn is not None and sc.model_turn.parts:
                for part in sc.model_turn.parts:
                    if part.inline_data is not None and part.inline_data.data:
                        await self._on_model_audio(part.inline_data.data)
            if sc.output_transcription is not None and sc.output_transcription.text:
                conv.turns.model_text(sc.output_transcription.text)
                await self._send_json({"type": "transcript", "role": "agent", "text": sc.output_transcription.text,
                                       "final": bool(sc.output_transcription.finished)})
            if sc.turn_complete:
                turn = conv.turns.model_turn_complete()
                if turn is not None:
                    conv.metrics.model_turns += 1
                    answered = next((u for u in conv.turns.user_turns if u.seq == turn.after_user_seq), None)
                    if answered is not None and answered.seq not in self._lang_counted and answered.text.strip():
                        self._lang_counted.add(answered.seq)
                        conv.metrics.languages[answered.lang.value] += 1
                if self._go_away_pending and not self._tool_tasks:
                    self._go_away_pending = False
                    self._reconnect_requested.set()
                self._turn_has_tools = False
                self._end_turn("completed")
                await self._send_json({"type": "turn_complete"})
                await self._send_json({"type": "status", "state": "listening"})

        if msg.tool_call is not None and msg.tool_call.function_calls:
            self._turn_has_tools = True
            if self._turn_span is not None:
                self._turn_span.set_attribute("voice.with_tools", True)
            conv.turns.model_activity()
            await self._send_json({"type": "status", "state": "thinking"})
            calls = list(msg.tool_call.function_calls)
            task = asyncio.create_task(self._run_tools(session, calls))
            key = ",".join(fc.id or fc.name or "" for fc in calls)
            self._tool_tasks[key] = task
            task.add_done_callback(functools.partial(self._forget_task, key))
        if msg.tool_call_cancellation is not None and msg.tool_call_cancellation.ids:
            # The user barged in while a tool ran. Writes are idempotent and run to completion
            # (never half-done); we only skip sending a stale response.
            log.info("live.tool_cancelled", session_id=conv.id, n=len(msg.tool_call_cancellation.ids))

    def _forget_task(self, key: str, _task: asyncio.Task[None]) -> None:
        self._tool_tasks.pop(key, None)

    async def _run_tools(self, session: Any, calls: list[types.FunctionCall]) -> None:
        parent = self._turn_span or trace.INVALID_SPAN
        with trace.use_span(parent, end_on_exit=False):  # tool.* spans become children of this turn
            responses = await self.conv.handle_function_calls(calls)
        async with self._send_lock:
            with contextlib.suppress(Exception):
                await session.send_tool_response(function_responses=responses)

    async def _on_user_transcript(self, tr: types.Transcription) -> None:
        conv = self.conv
        before = conv.turns.current_user_seq
        turn = conv.turns.user_transcript(tr.text or "", lang_hint=tr.language_code, finished=bool(tr.finished))
        if turn.seq != before:
            conv.metrics.user_turns += 1
            if self._turn_span is not None and self._turn_awaits_transcript:
                self._turn_span.set_attribute("voice.turn.seq", turn.seq)
                self._turn_span.set_attribute("voice.lang", turn.lang.value)
                self._turn_awaits_transcript = False
            else:
                self._begin_turn("speech", turn.seq, turn.lang.value)
            await self._send_json(timeline_step(f"heard-{turn.seq}", "heard", "Heard user", status="ok"))
        cur_model = conv.turns.current_model_turn
        if cur_model is None or cur_model.interrupted:
            if not self._awaiting_first_audio:
                self._speech_end_at = None  # new spoken turn: no authoritative end yet
            self._awaiting_first_audio = True
            self._last_transcript_at = time.monotonic()
        if turn.closed:
            conv.ctx.pending.prefetch(turn)  # a reply to a read-back: start the yes/no check now
        await self._send_json({"type": "transcript", "role": "user", "text": tr.text, "final": bool(tr.finished),
                               "seq": turn.seq, "lang": turn.lang.value})
        await self._send_json({"type": "language", "code": turn.lang.value, "label": LANG_LABELS[turn.lang]})

    def _estimate_speech_end(self) -> float | None:
        """End of the user's speech for TTFA.

        Priority: the server VAD end signal or the moment a typed turn was sent. Otherwise the earlier of
        (a) the last voiced mic frame and (b) the last input-transcript fragment. Under constant loud
        noise (a) keeps moving forward, so (b) bounds it.
        """
        if self._speech_end_at is not None:
            return self._speech_end_at
        cands = [t for t in (self._gate.last_voiced_at, self._last_transcript_at) if t is not None]
        return min(cands) if cands else None

    async def _on_model_audio(self, data: bytes) -> None:
        conv = self.conv
        turn = conv.turns.model_audio()
        now = time.monotonic()
        self._turn_audio_bytes += len(data)
        if self._awaiting_first_audio:
            self._awaiting_first_audio = False
            self._answered_span = self._turn_span
            end = self._estimate_speech_end()
            if end and 0 <= now - end < 30:
                ttfa = (now - end) * 1000
                conv.metrics.ttfa_ms.append(ttfa)
                if self._turn_span is not None:
                    self._turn_span.set_attribute("voice.ttfa_ms", round(ttfa))
                    self._turn_span.add_event("first_audio", {"voice.ttfa_ms": round(ttfa)})
                await self._send_json({"type": "latency", "ttfa_ms": round(ttfa), "with_tools": self._turn_has_tools,
                                       "model_turn": turn.seq})
            await self._send_json({"type": "status", "state": "speaking"})
        conv.metrics.audio_out_s += len(data) / (2 * OUTPUT_RATE)
        await self._send_bytes(data)
