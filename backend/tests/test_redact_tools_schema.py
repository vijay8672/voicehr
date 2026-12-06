"""Redaction, tool schema validity and the Live config builder."""

import json

import structlog
from google.genai import types

from app.agent.live import EnergyGate, build_live_config
from app.agent.prompts import build_system_instruction
from app.agent.tools import ARG_MODELS, MANAGER_ONLY, TOOL_SCHEMAS, function_declarations
from app.config import Settings
from app.security.redact import hash_id, scrub, structlog_redactor

from .conftest import NOW


def test_scrub_secrets_and_pii() -> None:
    text = ("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.abcdefghijk Bearer abc.def "
            "mail priya@acme.in phone +91 9876543210 fake.ABCDEFGHIJKLMNOPQRSTU")
    out = scrub(text, ("Priya Reddy",))
    for leaked in ("eyJhbGci", "abc.def", "priya@acme.in", "9876543210", "ABCDEFGHIJKLMNOP"):
        assert leaked not in out


def test_redact_sensitive_keys() -> None:
    ev = {"event": "x", "password": "p", "access_token": "t", "transcript": "naaku leave", "audio": b"\x00" * 10,
          "employee_name": "Priya", "user_hash": "abc", "ms": 12, "nested": {"authorization": "Bearer x"}}
    out = structlog_redactor(None, "info", dict(ev))
    assert out["password"] == "[redacted]" or out["password"].startswith("[redacted")
    assert "naaku" not in json.dumps(out, default=str)
    assert out["audio"] == "[10 bytes]"
    assert "Priya" not in str(out["employee_name"])
    assert out["user_hash"] == "abc" and out["ms"] == 12
    assert "Bearer x" not in json.dumps(out["nested"])


def test_hash_id_stable_and_salted() -> None:
    assert hash_id("E1", "s") == hash_id("E1", "s") != hash_id("E1", "t")
    assert len(hash_id("E1", "s")) == 12


def test_logger_never_emits_secrets(capsys) -> None:
    from app.observability.logging import configure_logging

    configure_logging("INFO")
    structlog.get_logger("t").info("login", password="hunter2", detail="Bearer abc.def.ghi")
    out = capsys.readouterr().out
    assert "hunter2" not in out and "abc.def.ghi" not in out


def test_every_tool_has_schema_and_arg_model() -> None:
    assert set(TOOL_SCHEMAS) == set(ARG_MODELS)
    for name, spec in TOOL_SCHEMAS.items():
        assert spec["parameters"]["type"] == "object", name
        for req in spec["parameters"]["required"]:
            assert req in spec["parameters"]["properties"], (name, req)
        assert len(spec["description"]) > 20


def test_declarations_filter_manager_tools() -> None:
    emp = {d.name for d in function_declarations(is_manager=False)}
    mgr = {d.name for d in function_declarations(is_manager=True)}
    assert not (emp & MANAGER_ONLY) and MANAGER_ONLY <= mgr
    leave = next(d for d in function_declarations(is_manager=False) if d.name == "prepare_leave_request")
    assert leave.parameters is not None and leave.parameters.type == types.Type.OBJECT
    assert set(leave.parameters.required or []) == {"leave_type", "start_date"}
    assert leave.parameters.properties["half_day_period"].enum == ["first_half", "second_half"]
    assert leave.behavior == types.Behavior.BLOCKING


def test_system_instruction_contains_today_and_rules() -> None:
    s = build_system_instruction(first_name="Priya", is_manager=False, preferred_language="te-IN", now_ist=NOW)
    assert "Thursday, 3 December 2026" in s and "Telugu" in s and "Shall I go ahead?" in s
    assert "MANAGER" not in s
    m = build_system_instruction(first_name="Anil", is_manager=True, preferred_language=None, now_ist=NOW)
    assert "prepare_approval_decision" in m


async def test_live_config(make_harness) -> None:
    h = await make_harness("anil")
    cfg = build_live_config(Settings(env="test", google_cloud_project="p", live_session_resumption=True), h.conv,
                            resume_handle="h1")
    assert cfg.response_modalities == [types.Modality.AUDIO]
    aad = cfg.realtime_input_config.automatic_activity_detection
    assert aad.start_of_speech_sensitivity == types.StartSensitivity.START_SENSITIVITY_HIGH
    assert aad.silence_duration_ms == 500
    assert cfg.realtime_input_config.activity_handling == types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS
    assert cfg.session_resumption.handle == "h1"
    assert cfg.context_window_compression.sliding_window.target_tokens == 16000
    assert cfg.enable_affective_dialog is False  # no emotion inference at work (EU AI Act Art. 5(1)(f))
    names = {d.name for d in cfg.tools[0].function_declarations}
    assert "prepare_approval_decision" in names


def test_energy_gate_tracks_voice_vs_noise() -> None:
    import array

    g = EnergyGate()
    quiet = array.array("h", [50, -50] * 160).tobytes()
    loud = array.array("h", [8000, -8000] * 160).tobytes()
    for i in range(20):
        g.feed(quiet, float(i))
    assert g.last_voiced_at is None
    g.feed(loud, 21.0)
    assert g.last_voiced_at == 21.0


def test_extract_passages_cleans_html_and_dedupes() -> None:
    from app.grounding.policy_search import extract_passages

    data = {
        "extractive_answers": [{"content": "No <b>casual</b> leave during blackout &amp; audit."}],
        "extractive_segments": [{"content": "Leave policy.   " + "x" * 2000}],
    }
    out = extract_passages(data, segment_chars=100)
    assert out[0] == "No casual leave during blackout & audit."
    assert len(out) == 2 and len(out[1]) == 100
    assert extract_passages({}) == []
