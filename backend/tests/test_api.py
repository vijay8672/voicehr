"""REST + WebSocket auth surface (MOCK mode)."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(env="test", mock_hrms=True, google_cloud_project="")))


def test_health(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200
    cfg = client.get("/api/config").json()
    assert cfg["model"] == "gemini-3.8-live" and cfg["region"] == "asia-south1"


def test_login_sets_httponly_cookie_and_no_token_leak(client: TestClient) -> None:
    r = client.post("/api/auth/login", json={"username": "priya", "password": "demo"})
    assert r.status_code == 200
    assert "fake." not in r.text and "token" not in r.text
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=lax" in sc
    assert client.get("/api/auth/me").json()["name"] == "Priya Reddy"


def test_bad_login(client: TestClient) -> None:
    assert client.post("/api/auth/login", json={"username": "priya", "password": "x"}).status_code == 401


def test_requires_auth(client: TestClient) -> None:
    for path in ("/api/auth/me", "/api/my/requests", "/api/approvals", "/metrics/summary", "/api/audit"):
        assert client.get(path).status_code == 401
    assert client.post("/api/voice/ticket").status_code == 401


def test_tampered_cookie_rejected(client: TestClient) -> None:
    client.post("/api/auth/mock-login", json={"username": "priya"})
    val = client.cookies.get("vhr_session")
    client.cookies.clear()
    client.cookies.set("vhr_session", val[:-2] + ("00" if not val.endswith("00") else "11"))
    assert client.get("/api/auth/me").status_code == 401


def test_manager_only_routes(client: TestClient) -> None:
    client.post("/api/auth/mock-login", json={"username": "ravi"})
    assert client.get("/api/approvals").status_code == 403
    assert "recent_sessions" not in client.get("/metrics/summary").json()
    client.post("/api/auth/mock-login", json={"username": "anil"})
    items = client.get("/api/approvals").json()["items"]
    assert items and items[0]["employee_name"] == "Suresh Yadav"
    assert "recent_sessions" in client.get("/metrics/summary").json()


def test_ws_rejects_bad_origin_and_unauthenticated(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as e1, \
            client.websocket_connect("/ws/voice", headers={"origin": "https://evil.example"}):
        pass
    assert e1.value.code == 4403
    with pytest.raises(WebSocketDisconnect) as e2, \
            client.websocket_connect("/ws/voice", headers={"origin": "http://localhost:4000"}):
        pass
    assert e2.value.code == 4401


def test_ws_ticket_is_single_use(client: TestClient) -> None:
    client.post("/api/auth/mock-login", json={"username": "priya"})
    ticket = client.post("/api/voice/ticket").json()["ticket"]
    client.cookies.clear()
    with client.websocket_connect(f"/ws/voice?ticket={ticket}", headers={"origin": "http://localhost:4000"}) as ws:
        first = ws.receive_json()
        assert first["code"] == "GEMINI_NOT_CONFIGURED"  # authenticated; Gemini disabled in this test
    with pytest.raises(WebSocketDisconnect) as e, \
            client.websocket_connect(f"/ws/voice?ticket={ticket}", headers={"origin": "http://localhost:4000"}):
        pass
    assert e.value.code == 4401


def test_login_rate_limited(client: TestClient) -> None:
    codes = [client.post("/api/auth/login", json={"username": "x", "password": "y"}).status_code for _ in range(12)]
    assert 429 in codes


def test_security_headers(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"


def test_slots_hold_two_sessions(client: TestClient) -> None:
    client.post("/api/auth/mock-login", json={"username": "priya"}, headers={"X-VHR-Slot": "emp"})
    client.post("/api/auth/mock-login", json={"username": "anil"}, headers={"X-VHR-Slot": "mgr"})
    assert client.get("/api/auth/me", headers={"X-VHR-Slot": "emp"}).json()["name"] == "Priya Reddy"
    assert client.get("/api/auth/me", headers={"X-VHR-Slot": "mgr"}).json()["name"] == "Anil Sharma"
    assert client.get("/api/auth/me").status_code == 401


def test_production_refuses_dev_secrets() -> None:
    import pytest
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError):
        Settings(env="prod", _env_file=None)  # type: ignore[call-arg]
    ok = Settings(env="prod", session_secret="x" * 48, hash_salt="y" * 32, _env_file=None)  # type: ignore[call-arg]
    assert ok.is_production


def test_health_aliases_for_cloud_run(client) -> None:  # type: ignore[no-untyped-def]
    for path in ("/healthz", "/health", "/readyz", "/ready"):
        assert client.get(path).status_code == 200


def test_demo_reset_restores_seed_and_keeps_session(client: TestClient) -> None:
    client.post("/api/auth/mock-login", json={"username": "anil"})
    before = client.get("/api/approvals").json()["items"]
    assert len(before) == 1
    assert client.post("/api/demo/reset").json() == {"status": "ok"}
    after = client.get("/api/approvals").json()["items"]
    assert [i["id"] for i in after] == [i["id"] for i in before]
    assert client.get("/api/auth/me").status_code == 200


def test_demo_reset_requires_sign_in(client: TestClient) -> None:
    assert client.post("/api/demo/reset").status_code == 401


async def test_fake_hrms_reset_drops_new_requests_and_keeps_tokens() -> None:
    import datetime as dt

    from app.hrms.fake import FAKE_PASSWORD, FakeHRMS
    from app.hrms.models import LeaveCreate

    fake = FakeHRMS()
    tok = (await fake.login("priya", FAKE_PASSWORD)).access_token
    seeded = set(fake.requests)
    day = dt.date.today() + dt.timedelta(days=30)
    while day.weekday() == 6:
        day += dt.timedelta(days=1)
    await fake.create_leave_request(
        tok, LeaveCreate(leave_type_id="lt_sl", start_date=day, end_date=day), idempotency_key="k1")
    assert set(fake.requests) != seeded
    await fake.reset()
    assert set(fake.requests) == seeded
    assert (await fake.get_profile(tok)).name == "Priya Reddy"
