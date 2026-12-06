"""Optional live tests. They are gated by environment variables and skipped in CI by default.

RUN_STAGING_TESTS=1 HRMS_USERNAME=.. HRMS_PASSWORD=.. HRMS_TENANT_SLUG=..  -> read-only HRMS calls
RUN_GEMINI_TESTS=1 GOOGLE_CLOUD_PROJECT=..                                  -> one Gemini Live round trip
"""

import os

import pytest

from app.hrms.client import HttpHRMSClient


@pytest.mark.staging
@pytest.mark.skipif(os.environ.get("RUN_STAGING_TESTS") != "1", reason="RUN_STAGING_TESTS!=1")
async def test_staging_read_only_flow() -> None:
    c = HttpHRMSClient(os.environ.get("HRMS_BASE_URL", "https://staging.app.ziantrix.com/api/v1"),
                       tenant_slug=os.environ.get("HRMS_TENANT_SLUG", ""))
    tok = (await c.login(os.environ["HRMS_USERNAME"], os.environ["HRMS_PASSWORD"])).access_token
    prof = await c.get_profile(tok)
    assert prof.employee_id
    await c.get_attendance_status(tok)
    assert isinstance(await c.get_leave_balances(tok), list)
    await c.get_leave_policy(tok)
    assert isinstance(await c.list_leave_types(tok), list)
    await c.aclose()


@pytest.mark.gemini
@pytest.mark.skipif(os.environ.get("RUN_GEMINI_TESTS") != "1", reason="RUN_GEMINI_TESTS!=1")
async def test_gemini_live_tool_call_roundtrip() -> None:
    from google import genai
    from google.genai import types

    from app.agent.tools import function_declarations

    client = genai.Client(vertexai=True, project=os.environ["GOOGLE_CLOUD_PROJECT"],
                          location=os.environ.get("GEMINI_LOCATION", "asia-south1"))
    cfg = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        system_instruction="HR assistant. For leave requests call prepare_leave_request with dates as spoken.",
        tools=[types.Tool(function_declarations=function_declarations(is_manager=False))],
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )
    got_call = None
    async with client.aio.live.connect(model=os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.8-live"),
                                       config=cfg) as s:
        await s.send_realtime_input(text="mujhe kal casual leave chahiye")
        async for m in s.receive():
            if m.tool_call:
                got_call = m.tool_call.function_calls[0]
                break
    assert got_call is not None and got_call.name == "prepare_leave_request"
    assert got_call.args.get("start_date")
