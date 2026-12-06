"""Per-turn OpenTelemetry spans: shape, latency attributes, client-measured latency and no PII."""

import asyncio

import pytest
from google.genai import types
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.config import Settings
from app.observability import tracing
from tests.test_live_bridge import FakeLiveSession, _bridge, msg

_EXPORTER = InMemorySpanExporter()


@pytest.fixture
def spans() -> InMemorySpanExporter:
    # The global tracer provider can be set once per process: install it once, clear between tests.
    tracing.setup_tracing(Settings(env="test"), exporter=_EXPORTER)
    _EXPORTER.clear()
    return _EXPORTER


def _audio(n: int = 480) -> types.LiveServerMessage:
    return msg(server_content=types.LiveServerContent(model_turn=types.Content(
        parts=[types.Part(inline_data=types.Blob(data=b"\x01\x00" * n, mime_type="audio/pcm;rate=24000"))])))


async def test_spoken_turn_with_tool_and_client_latency(make_harness, spans) -> None:
    h, b, _js, _ = await _bridge(make_harness)
    s = FakeLiveSession()
    await b._on_message(s, msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="how many casual leaves do I have", finished=True))))
    await b._on_message(s, msg(voice_activity_detection_signal=types.VoiceActivityDetectionSignal(
        vad_signal_type=types.VadSignalType.VAD_SIGNAL_TYPE_EOS)))
    await b._on_message(s, msg(tool_call=types.LiveServerToolCall(function_calls=[
        types.FunctionCall(id="c1", name="get_my_leave_balances", args={})])))
    for _ in range(100):
        if s.tool_responses:
            break
        await asyncio.sleep(0.01)
    await b._on_message(s, _audio())
    b.record_client_latency(812.4)  # the browser reports when the answer became audible
    await b._on_message(s, _audio())
    await b._on_message(s, msg(server_content=types.LiveServerContent(turn_complete=True)))

    by_name = {sp.name: sp for sp in spans.get_finished_spans()}
    turn, tool, heard = by_name["voice.turn"], by_name["tool.get_my_leave_balances"], by_name["voice.heard"]
    assert tool.parent is not None and tool.parent.span_id == turn.context.span_id
    assert heard.parent is not None and heard.parent.span_id == turn.context.span_id
    attrs = turn.attributes or {}
    assert attrs["voice.turn.kind"] == "speech" and attrs["voice.turn.outcome"] == "completed"
    assert attrs["voice.with_tools"] is True and attrs["voice.ttfa_ms"] >= 0
    assert attrs["voice.client_ttfa_ms"] == 812 and attrs["voice.audio_out_ms"] == 40
    assert {e.name for e in turn.events} >= {"user_speech_end", "first_audio"}
    assert (tool.attributes or {})["tool.status"] == "ok"
    assert heard.end_time - heard.start_time == pytest.approx(812.4e6, rel=1e-3)
    assert h.conv.metrics.client_ttfa_ms == [812.4]
    # privacy: no transcript text and no names anywhere in span attributes
    dumped = " ".join(str(v) for sp in spans.get_finished_spans() for v in (sp.attributes or {}).values())
    assert "casual leaves" not in dumped and "Priya" not in dumped


async def test_barge_in_supersedes_turn_and_rejects_bad_client_latency(make_harness, spans) -> None:
    h, b, _js, _ = await _bridge(make_harness)
    s = FakeLiveSession()
    b._session = s
    b._session_ready.set()
    await b.send_text("apply leave tomorrow")
    await b._on_message(s, _audio())
    await b._on_message(s, msg(server_content=types.LiveServerContent(interrupted=True)))
    await b._on_message(s, msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="no wait", finished=True))))
    b.record_client_latency(-5)
    b.record_client_latency(120_000)
    await b.close()
    turns = [sp for sp in spans.get_finished_spans() if sp.name == "voice.turn"]
    assert [(t.attributes or {})["voice.turn.outcome"] for t in turns] == ["superseded", "session_closed"]
    assert (turns[0].attributes or {})["voice.interrupted"] is True
    assert h.conv.metrics.client_ttfa_ms == []


async def test_tracing_disabled_by_default_is_a_noop(make_harness) -> None:
    # With TRACE_EXPORTER=none nothing is installed; the bridge still works (spans are non-recording).
    _, b, _js, _ = await _bridge(make_harness)
    b._session = FakeLiveSession()
    b._session_ready.set()
    await b.send_text("hello")
    b.record_client_latency(500)
    await b.close()


async def test_speech_turn_starts_at_start_of_speech(make_harness, spans) -> None:
    _, b, _js, _ = await _bridge(make_harness)
    s = FakeLiveSession()

    def vad(t: types.VadSignalType) -> types.LiveServerMessage:
        return msg(voice_activity_detection_signal=types.VoiceActivityDetectionSignal(vad_signal_type=t))

    await b._on_message(s, vad(types.VadSignalType.VAD_SIGNAL_TYPE_SOS))
    await b._on_message(s, vad(types.VadSignalType.VAD_SIGNAL_TYPE_EOS))
    await b._on_message(s, msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="mujhe kal chutti chahiye", finished=True))))
    await b._on_message(s, _audio())
    await b._on_message(s, msg(server_content=types.LiveServerContent(turn_complete=True)))
    turns = [sp for sp in spans.get_finished_spans() if sp.name == "voice.turn"]
    assert len(turns) == 1  # the transcript joined the turn opened at start of speech
    attrs = turns[0].attributes or {}
    assert attrs["voice.turn.seq"] == 1 and attrs["voice.turn.outcome"] == "completed"
    assert [e.name for e in turns[0].events] == ["user_speech_end", "first_audio"]
