"""Browser ↔ VoiceHR WebSocket (``/ws/voice``).

Client → server:
  * binary frames: PCM16 mono 16 kHz microphone audio, about 20 ms each
  * JSON ``{"type":"text","text":...}``: typed turn
  * JSON ``{"type":"confirm","decision":"confirm"|"cancel"}``: ConfirmationCard tap
  * JSON ``{"type":"location","lat":..,"lng":..,"accuracy":..}``: user-consented geolocation
  * JSON ``{"type":"client_latency","ms":...}``: browser-measured end of speech → answer audible
  * JSON ``{"type":"stop"}``

Server → client:
  * binary frames: PCM16 mono 24 kHz model audio
  * JSON events: ready, status, transcript, language, latency, interrupted, turn_complete, timeline,
    confirmation, hr_event, error, session_end
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import structlog
from fastapi import WebSocket, WebSocketDisconnect
from opentelemetry import trace

from app.agent.live import LiveClientProvider, LiveVoiceBridge
from app.agent.session import ConversationSession, Deps
from app.config import Settings
from app.observability.tracing import tracer
from app.security.auth import AuthSession, SessionStore
from app.security.ratelimit import KeyedRateLimiter

log = structlog.get_logger(__name__)

MAX_AUDIO_FRAME = 64 * 1024
MAX_TEXT = 500
# About 2-3 minutes of agent audio: only a client that stopped reading (dead tab, frozen network) fills it.
MAX_OUTBOUND = 2048


class Outbound:
    """Ordered, non-blocking sends to the browser through one writer task.

    Callers (the Gemini receive loop, tools, notifications) enqueue and return at once, so a slow client
    never stalls reading from Gemini. A client that stops reading entirely overflows the bounded queue
    and the session ends, instead of buffering without limit.
    """

    def __init__(self, ws: WebSocket, maxsize: int = MAX_OUTBOUND) -> None:
        self._ws = ws
        self._q: asyncio.Queue[tuple[bool, str | bytes] | None] = asyncio.Queue(maxsize)
        self.failed = asyncio.Event()
        self.overflowed = False  # the client stopped reading (as opposed to having disconnected)
        self._closing = False
        self._task: asyncio.Task[None] = asyncio.create_task(self._run(), name="ws-writer")

    def put(self, payload: str | bytes) -> None:
        if self._closing or self.failed.is_set():
            return
        try:
            self._q.put_nowait((isinstance(payload, bytes), payload))
        except asyncio.QueueFull:
            log.warning("ws.outbound_overflow", queued=self._q.qsize())
            self.overflowed = True
            self.failed.set()

    async def _run(self) -> None:
        while (item := await self._q.get()) is not None:
            is_bytes, payload = item
            try:
                if is_bytes:
                    await self._ws.send_bytes(payload)  # type: ignore[arg-type]
                else:
                    await self._ws.send_text(payload)  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001 - the client went away; the session ends
                self.failed.set()
                return

    async def aclose(self, timeout_s: float = 2.0) -> None:
        """Send what is queued (e.g. the final session_end), then stop."""
        self._closing = True
        with contextlib.suppress(asyncio.QueueFull):
            self._q.put_nowait(None)
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout_s)
        except (TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
            self._task.cancel()


def origin_allowed(origin: str | None, settings: Settings, host: str | None) -> bool:
    if not origin:
        return not settings.is_production  # native/test clients locally; browsers always send Origin
    if origin in settings.frontend_origins:
        return True
    # same-origin deployments (frontend served by the same host)
    return bool(host) and origin.split("://", 1)[-1] == host


async def voice_endpoint(
    ws: WebSocket, *, settings: Settings, sessions: SessionStore, deps: Deps, ws_limiter: KeyedRateLimiter,
    live_clients: LiveClientProvider | None = None,
) -> None:
    if not origin_allowed(ws.headers.get("origin"), settings, ws.headers.get("host")):
        await ws.close(code=4403, reason="origin not allowed")
        return
    auth: AuthSession | None = sessions.verify_cookie(ws.cookies.get(settings.session_cookie_name)) or \
        sessions.redeem_ticket(ws.query_params.get("ticket"))
    if auth is None:
        await ws.close(code=4401, reason="unauthenticated")
        return
    if not ws_limiter.allow(auth.user_hash):
        await ws.close(code=4429, reason="too many sessions")
        return
    await ws.accept()

    out = Outbound(ws)

    async def send_json(event: dict[str, Any]) -> None:
        out.put(json.dumps(event, default=str, ensure_ascii=False))

    async def send_bytes(data: bytes) -> None:
        out.put(data)

    conv = ConversationSession(auth, deps, send_json)
    structlog.contextvars.bind_contextvars(session_id=conv.id, user_hash=auth.user_hash, tenant=auth.tenant)
    log.info("voice.session_start", role=conv.metrics.role)

    if not settings.gemini_live_enabled or not settings.google_cloud_project:
        await send_json({"type": "error", "code": "GEMINI_NOT_CONFIGURED",
                         "message": "Set GOOGLE_CLOUD_PROJECT to enable Gemini Live voice."})
        await out.aclose()
        await conv.close()
        await ws.close(code=1011)
        return

    # Root span of this conversation's trace. Turn, connect and tool spans hang off it (tasks created
    # below inherit it through contextvars). No PII: role, model and the salted user hash only.
    session_span = tracer().start_span("voice.session", attributes={
        "voice.session_id": conv.id, "voice.role": conv.metrics.role, "enduser.hash": auth.user_hash,
        "gen_ai.request.model": settings.gemini_live_model, "cloud.region": settings.gemini_location})
    session_ctx = trace.use_span(session_span, end_on_exit=False)
    session_ctx.__enter__()

    bridge = LiveVoiceBridge(conv, settings, send_json, send_bytes, client_provider=live_clients)
    conv.start_watch(bridge.announce)
    await send_json({"type": "ready", "session_id": conv.id, "model": settings.gemini_live_model,
                     "region": settings.gemini_location, "user": auth.public(),
                     "audio": {"in_rate": 16000, "out_rate": 24000, "format": "pcm16"}})

    async def reader() -> None:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if (data := msg.get("bytes")) is not None:
                if len(data) <= MAX_AUDIO_FRAME:
                    await bridge.send_audio(data)
                continue
            raw = msg.get("text")
            if not raw or len(raw) > 4096:
                continue
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            kind = ev.get("type")
            if kind == "text" and isinstance(ev.get("text"), str) and ev["text"].strip():
                await bridge.send_text(ev["text"].strip()[:MAX_TEXT])
            elif kind == "confirm" and ev.get("decision") in ("confirm", "cancel"):
                await bridge.tap(ev["decision"] == "confirm")
            elif kind == "client_latency" and isinstance(ev.get("ms"), int | float):
                bridge.record_client_latency(float(ev["ms"]))
            elif kind == "location":
                with contextlib.suppress(TypeError, ValueError):
                    acc = ev.get("accuracy")
                    conv.set_location(float(ev["lat"]), float(ev["lng"]), float(acc) if acc is not None else None)
            elif kind == "stop":
                return

    reader_task = asyncio.create_task(reader(), name="ws-reader")
    bridge_task = asyncio.create_task(bridge.run(), name="live-bridge")
    writer_failed = asyncio.create_task(out.failed.wait(), name="ws-writer-failed")
    reason = "client_closed"
    try:
        done, _ = await asyncio.wait({reader_task, bridge_task, writer_failed},
                                     timeout=settings.max_voice_session_s, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            reason = "max_session_length"
        elif bridge_task in done:
            reason = "live_ended"
        elif writer_failed in done and out.overflowed:
            reason = "client_not_reading"
    except WebSocketDisconnect:
        pass
    finally:
        await bridge.close()
        for t in (reader_task, bridge_task, writer_failed):
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        await send_json({"type": "session_end", "reason": reason, "metrics": conv.metrics.snapshot()})
        await out.aclose()
        await conv.close()
        snap = conv.metrics.snapshot()
        session_span.set_attribute("voice.end_reason", reason)
        for k in ("duration_s", "user_turns", "tool_calls", "tool_errors", "interruptions", "reconnects",
                  "ttfa_ms_p50", "client_ttfa_ms_p50", "audio_frames_dropped"):
            if snap.get(k) is not None:
                session_span.set_attribute(f"voice.{k}", snap[k])
        session_ctx.__exit__(None, None, None)
        session_span.end()
        log.info("voice.session_end", reason=reason, **{k: v for k, v in conv.metrics.snapshot().items()
                                                        if k in ("duration_s", "tool_calls", "successful_writes",
                                                                 "ttfa_ms_p50", "interruptions")})
        structlog.contextvars.clear_contextvars()
        with contextlib.suppress(Exception):
            await ws.close()
