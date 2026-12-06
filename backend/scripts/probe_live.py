"""Probe Gemini Live on Vertex AI with the exact production config (text in -> audio out + tool call).

Usage: python scripts/probe_live.py [--model gemini-3.8-live] [--location asia-south1]
Needs ADC (gcloud auth application-default login) and GOOGLE_CLOUD_PROJECT.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time

from google import genai
from google.genai import types

from app.agent.tools import function_declarations


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.8-live"))
    ap.add_argument("--location", default=os.environ.get("GEMINI_LOCATION", "asia-south1"))
    ap.add_argument("--project", default=os.environ.get("GOOGLE_CLOUD_PROJECT"))
    ap.add_argument("--text", default="Naaku repu casual leave kavali")
    a = ap.parse_args()
    client = genai.Client(vertexai=True, project=a.project, location=a.location)
    cfg = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        system_instruction="You are an HR voice assistant. Today is Thursday 3 December 2026. "
                           "For leave requests call prepare_leave_request with dates as the user said them.",
        tools=[types.Tool(function_declarations=function_declarations(is_manager=False))],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        session_resumption=types.SessionResumptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(
            trigger_tokens=32000, sliding_window=types.SlidingWindow(target_tokens=16000)),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_LOW,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                prefix_padding_ms=200, silence_duration_ms=500),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            turn_coverage=types.TurnCoverage.TURN_INCLUDES_ONLY_ACTIVITY),
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Kore"))),
    )
    t0 = time.perf_counter()
    async with client.aio.live.connect(model=a.model, config=cfg) as s:
        print(f"connected in {(time.perf_counter()-t0)*1000:.0f} ms")
        t1 = time.perf_counter()
        await s.send_realtime_input(text=a.text)
        first_audio = None
        audio_bytes = 0
        done_turns = 0
        transcript = ""
        while done_turns < 2:
            async for m in s.receive():
                if m.session_resumption_update and m.session_resumption_update.new_handle:
                    print("resumption handle received")
                if m.usage_metadata:
                    print("usage:", m.usage_metadata.prompt_token_count, m.usage_metadata.response_token_count)
                if m.tool_call:
                    for fc in m.tool_call.function_calls:
                        print("TOOL CALL", fc.name, dict(fc.args or {}))
                        await s.send_tool_response(function_responses=[types.FunctionResponse(
                            id=fc.id, name=fc.name, response={
                                "status": "awaiting_confirmation", "pending_action_id": "pa_test",
                                "readback": "Casual Leave, 1 day on Friday, 4 December 2026. You will have 4 "
                                            "Casual Leave left. Shall I go ahead?"})])
                sc = m.server_content
                if sc:
                    if sc.model_turn and sc.model_turn.parts:
                        for p in sc.model_turn.parts:
                            if p.inline_data and p.inline_data.data:
                                if first_audio is None:
                                    first_audio = time.perf_counter()
                                    print(f"first audio after {(first_audio-t1)*1000:.0f} ms, mime={p.inline_data.mime_type}")
                                audio_bytes += len(p.inline_data.data)
                    if sc.output_transcription and sc.output_transcription.text:
                        transcript += sc.output_transcription.text
                    if sc.turn_complete:
                        done_turns += 1
                        print("turn_complete; transcript so far:", transcript)
                        if done_turns == 1 and "TOOL" not in transcript:
                            pass
            if done_turns >= 1 and first_audio is not None:
                break
        print(f"audio out: {audio_bytes} bytes (~{audio_bytes/48000:.1f}s @24k)")


if __name__ == "__main__":
    asyncio.run(main())
