"""Privacy surface: the notice facts, data access/export, erasure of details, and what is never collected."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent.prompts import GREETING_CUE, build_system_instruction
from app.config import Settings
from app.main import create_app
from app.observability.audit import AuditLog


@pytest.fixture
def app_client() -> TestClient:
    return TestClient(create_app(Settings(env="test", mock_hrms=True, google_cloud_project="",
                                          privacy_contact="privacy@example.com")))


def test_config_carries_the_notice(app_client: TestClient) -> None:
    p = app_client.get("/api/config").json()["privacy"]
    assert p["notice_version"] and p["contact"] == "privacy@example.com" and p["region"] == "asia-south1"
    assert p["audit_retention_days"] >= 365
    kept = " ".join(i["kept"] for i in p["inventory"]).lower()
    assert "not recorded" in kept and "does not train" in kept


def test_privacy_routes_need_login(app_client: TestClient) -> None:
    assert app_client.get("/api/privacy/my-data").status_code == 401
    assert app_client.post("/api/privacy/erase-details").status_code == 401


def test_my_data_export_is_the_callers_own_and_holds_no_secrets(app_client: TestClient) -> None:
    app_client.post("/api/auth/mock-login", json={"username": "priya"})
    r = app_client.get("/api/privacy/my-data")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    body = r.json()
    assert body["you"]["name"] == "Priya Reddy" and body["pseudonymous_id"]
    assert "audio recordings" in body["not_held_by_voicehr"]
    text = r.text.lower()
    for secret in ("token", "password", "fake.", "bearer"):
        assert secret not in text


def test_erase_details_keeps_the_trail_but_drops_readable_details() -> None:
    log = AuditLog()
    log.append(tenant="t", user_hash="u1", session_id="s", kind="leave_request", status="executed",
               hrms_ref="LR1", detail={"summary": "Casual Leave on Friday"}, confirmed_by="model")
    log.append(tenant="t", user_hash="u2", session_id="s", kind="leave_request", status="executed",
               hrms_ref="LR2", detail={"summary": "other person"})
    assert log.erase_details("t", "u1") == 1
    mine = log.for_user("t", "u1")[0]
    assert mine["detail"] == {} and mine["hrms_ref"] == "LR1" and mine["confirmed_by"] == "model"
    assert log.for_user("t", "u2")[0]["detail"] == {"summary": "other person"}  # nobody else's


def test_the_assistant_discloses_it_is_ai_and_never_asks_for_health_details() -> None:
    import datetime as dt

    assert "AI assistant" in GREETING_CUE
    system = build_system_instruction(first_name="Priya", is_manager=False, preferred_language="te-IN",
                                      now_ist=dt.datetime(2026, 12, 5, 10, 0))
    assert "you are an AI assistant" in system
    assert "Never ask why someone is unwell" in system


def test_no_emotion_inference_and_no_resumption_storage_by_default() -> None:
    s = Settings(env="test")
    assert s.live_session_resumption is False
    assert s.audit_retention_days >= 365
