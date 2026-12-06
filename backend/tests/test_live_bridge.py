"""Gemini Live bridge driven by synthetic LiveServerMessages (no network)."""

import asyncio
import contextlib
from typing import Any

from google.genai import types

from app.agent.live import LiveVoiceBridge
from app.config import Settings


class FakeLiveSession:
    def __init__(self, scripted: list[list[types.LiveServerMessage]] | None = None) -> None:
        self.tool_responses: list[list[types.FunctionResponse]] = []
        self.realtime: list[dict[str, Any]] = []
        self._scripted = scripted or []

    async def send_tool_response(self, *, function_responses):
        self.tool_responses.append(list(function_responses))

    async def send_realtime_input(self, **kw):
        self.realtime.append(kw)

    async def receive(self):
        if not self._scripted:
            await asyncio.sleep(3600)
        for m in self._scripted.pop(0):
            yield m


class FakeClient:
    def __init__(self, sessions: list[FakeLiveSession]) -> None:
        self.sessions = sessions
        self.configs: list[types.LiveConnectConfig] = []
        self.aio = self
        self.live = self

    @contextlib.asynccontextmanager
    async def connect(self, *, model, config):
        self.configs.append(config)
        yield self.sessions.pop(0)


async def _bridge(make_harness, user="priya", client=None, settings_kw=None):
    h = await make_harness(user)
    out_json: list[dict[str, Any]] = []
    out_bytes: list[bytes] = []

    async def sj(e):
        out_json.append(e)

    async def sb(b):
        out_bytes.append(b)

    settings = Settings(env="test", google_cloud_project="p", **(settings_kw or {}))
    b = LiveVoiceBridge(h.conv, settings, sj, sb, client=client or object())
    return h, b, out_json, out_bytes


def msg(**kw) -> types.LiveServerMessage:
    return types.LiveServerMessage(**kw)


async def test_transcript_audio_latency_and_barge_in(make_harness) -> None:
    h, b, js, bs = await _bridge(make_harness)
    s = FakeLiveSession()
    await b._on_message(s, msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="naaku repu leave kavali", finished=True))))
    assert any(e["type"] == "transcript" and e["role"] == "user" for e in js)
    assert any(e["type"] == "language" and e["label"] == "Tenglish" for e in js)
    pcm = b"\x01\x00" * 480
    await b._on_message(s, msg(server_content=types.LiveServerContent(model_turn=types.Content(
        parts=[types.Part(inline_data=types.Blob(data=pcm, mime_type="audio/pcm;rate=24000"))]))))
    assert bs == [pcm]
    lat = [e for e in js if e["type"] == "latency"]
    assert lat and lat[0]["ttfa_ms"] >= 0
    await b._on_message(s, msg(server_content=types.LiveServerContent(interrupted=True)))
    assert {"type": "interrupted"} in js
    assert h.conv.metrics.interruptions == 1
    await b._on_message(s, msg(server_content=types.LiveServerContent(turn_complete=True)))
    assert h.conv.turns.model_turns[-1].interrupted


async def test_tool_call_roundtrip_preserves_ids(make_harness) -> None:
    h, b, _js, _ = await _bridge(make_harness)
    s = FakeLiveSession()
    await b._on_message(s, msg(tool_call=types.LiveServerToolCall(function_calls=[
        types.FunctionCall(id="c1", name="get_my_leave_balances", args={}),
        types.FunctionCall(id="c2", name="prepare_leave_request", args={"leave_type": "casual", "start_date": "repu"}),
    ])))
    for _ in range(100):
        if s.tool_responses:
            break
        await asyncio.sleep(0.01)
    resp = {r.id: r for r in s.tool_responses[0]}
    assert resp["c1"].response["status"] == "ok"
    assert resp["c2"].response["status"] == "awaiting_confirmation"
    # tool/confirmation events go through the conversation's emit (the same socket in production)
    assert any(e.get("type") == "confirmation" and e.get("state") == "awaiting" for e in h.events)


async def test_resumption_handle_and_go_away(make_harness) -> None:
    _, b, _, _ = await _bridge(make_harness, settings_kw={"live_session_resumption": True})
    s = FakeLiveSession()
    await b._on_message(s, msg(session_resumption_update=types.LiveServerSessionResumptionUpdate(
        new_handle="H1", resumable=True)))
    assert b._resume_handle == "H1"
    await b._on_message(s, msg(go_away=types.LiveServerGoAway(time_left="60s")))
    assert b._reconnect_requested.is_set()


async def test_run_reconnects_with_handle_after_go_away(make_harness) -> None:
    first = FakeLiveSession([[
        msg(session_resumption_update=types.LiveServerSessionResumptionUpdate(new_handle="H9", resumable=True)),
        msg(go_away=types.LiveServerGoAway(time_left="60s")),
    ]])
    second = FakeLiveSession()
    client = FakeClient([first, second])
    _, b, _js, _ = await _bridge(make_harness, client=client, settings_kw={"live_session_resumption": True})
    task = asyncio.create_task(b.run())
    for _ in range(200):
        if len(client.configs) >= 2:
            break
        await asyncio.sleep(0.01)
    await b.close()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert client.configs[0].session_resumption.handle is None
    assert client.configs[1].session_resumption.handle == "H9"
    assert first.realtime and "session start" in first.realtime[0]["text"]  # greeting only once
    assert not second.realtime


async def test_text_and_tap_are_user_turns(make_harness) -> None:
    h, b, _js, _ = await _bridge(make_harness)
    s = FakeLiveSession()
    b._session = s
    b._session_ready.set()
    await b.send_text("how many casual leaves do I have")
    await b.tap(True)
    assert [t.source.value for t in h.conv.turns.user_turns] == ["text", "tap"]
    assert s.realtime[0]["text"].startswith("how many")
    assert "[tapped Confirm]" in s.realtime[1]["text"]


async def test_live_client_provider_loads_credentials_once(monkeypatch) -> None:
    from google.auth.credentials import AnonymousCredentials

    from app.agent.live import LiveClientProvider
    from app.core import gcp_auth

    loads = []

    def fake_load() -> AnonymousCredentials:
        loads.append(1)
        return AnonymousCredentials()

    monkeypatch.setattr(gcp_auth, "load_credentials", fake_load)
    p = LiveClientProvider(Settings(env="test", google_cloud_project="p"))
    first, second = await asyncio.gather(p.get(), p.get())
    assert first is second and await p.get() is first and len(loads) == 1  # shared across sessions
    p.invalidate()  # e.g. after a RefreshError: the next session reloads credentials
    assert await p.get() is not first and len(loads) == 2


async def test_mic_audio_never_waits_on_gemini_and_drops_oldest_when_backed_up(make_harness) -> None:
    from app.agent.live import MAX_PENDING_FRAMES

    _, b, _js, _ = await _bridge(make_harness)
    gate = asyncio.Event()

    class StalledSession(FakeLiveSession):
        async def send_realtime_input(self, **kw):
            await gate.wait()  # Gemini's socket is backed up
            self.realtime.append(kw)

    s = StalledSession()
    b._session = s
    b._session_ready.set()
    sender = asyncio.create_task(b._audio_sender(s))
    frames = [bytes([i % 256]) * 640 for i in range(MAX_PENDING_FRAMES + 10)]
    for f in frames:
        await asyncio.wait_for(b.send_audio(f), 0.05)  # the WebSocket reader is never held up
    assert b.conv.metrics.audio_frames_dropped >= 9
    gate.set()
    for _ in range(100):
        if b._audio_q.empty():
            break
        await asyncio.sleep(0.01)
    sender.cancel()
    sent = [kw["audio"].data for kw in s.realtime]
    assert sent[-1] == frames[-1]  # the newest speech is kept; the oldest was dropped


async def test_without_resumption_a_reconnect_is_seeded_with_a_summary(make_harness) -> None:
    """Default (zero data retention): no resumption handle is requested or used; context is carried by us."""
    first = FakeLiveSession([[
        msg(session_resumption_update=types.LiveServerSessionResumptionUpdate(new_handle="H9", resumable=True)),
        msg(go_away=types.LiveServerGoAway(time_left="60s")),
    ]])
    second = FakeLiveSession()
    client = FakeClient([first, second])
    h, b, _js, _ = await _bridge(make_harness, client=client)
    h.conv.turns.user_text("How many casual leaves do I have?")
    task = asyncio.create_task(b.run())
    for _ in range(200):
        if len(client.configs) >= 2:
            break
        await asyncio.sleep(0.01)
    await b.close()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert client.configs[0].session_resumption is None and client.configs[1].session_resumption is None
    assert b._resume_handle is None
    system = client.configs[1].system_instruction.parts[0].text
    assert "CONVERSATION SO FAR" in system and "casual leaves" in system
    assert client.configs[0].enable_affective_dialog is False
