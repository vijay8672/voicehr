"""Ziantrix VoiceHR backend: FastAPI app (REST + WebSocket voice gateway)."""


import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
import structlog
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.agent.live import LiveClientProvider
from app.agent.prompts import PROMPT_VERSION
from app.agent.reply_classifier import GeminiReplyClassifier
from app.agent.session import Deps
from app.config import Settings, get_settings
from app.core.gcp_auth import GcpCredentials
from app.grounding.policy_search import NoPolicySearch, PolicySearch, VertexAISearchPolicy
from app.hrms.client import HRMSEndpoints, HttpHRMSClient
from app.hrms.errors import HRMSAuthError, HRMSError, HRMSForbiddenError, HRMSUnavailableError
from app.hrms.fake import FAKE_PASSWORD, FakeHRMS
from app.hrms.protocol import HRMSClient
from app.observability.audit import AuditLog
from app.observability.events import EventBus
from app.observability.logging import configure_logging
from app.observability.loop_monitor import LoopLagStats, monitor_loop_lag
from app.observability.metrics import MetricsRegistry
from app.observability.tracing import setup_tracing, shutdown_tracing
from app.privacy import my_data_export, privacy_config
from app.security.auth import AuthSession, SessionStore
from app.security.ratelimit import KeyedRateLimiter
from app.security.redact import hash_id
from app.ws.voice_gateway import voice_endpoint

log = structlog.get_logger(__name__)


class AppState:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.hrms: HRMSClient = self._make_hrms(settings)
        self.sessions = SessionStore(settings.session_secret.get_secret_value(), settings.session_ttl_s)
        self.audit = AuditLog()
        self.bus = EventBus()
        self.metrics = MetricsRegistry()
        self.gcp_credentials = GcpCredentials()  # one login for Gemini and Vertex AI Search
        self.policy_search: PolicySearch = (
            VertexAISearchPolicy(settings.vertex_search_serving_config, settings.vertex_search_location,
                                 settings.vertex_search_mode, credentials=self.gcp_credentials)
            if settings.vertex_search_serving_config else NoPolicySearch()
        )
        self.deps = Deps(hrms=self.hrms, audit=self.audit, bus=self.bus, metrics=self.metrics,
                         policy_search=self.policy_search, pending_ttl_s=settings.pending_action_ttl_s,
                         tool_rate_per_min=settings.rate_limit_tool_calls_per_min)
        self.login_limiter = KeyedRateLimiter(settings.rate_limit_login_per_min)
        self.ws_limiter = KeyedRateLimiter(settings.rate_limit_ws_per_min)
        self.live_clients = LiveClientProvider(settings, self.gcp_credentials)
        if settings.confirm_classifier == "gemini" and settings.gemini_live_enabled and settings.google_cloud_project:
            # Same client (credentials, project, region) as the voice model.
            self.deps.reply_classifier = GeminiReplyClassifier(
                self.live_clients, model=settings.confirm_classifier_model,
                timeout_s=settings.confirm_classifier_timeout_s)
        self.loop_lag = LoopLagStats()
        self._ready_cache: tuple[float, bool] = (0.0, False)

    @staticmethod
    def _make_hrms(s: Settings) -> HRMSClient:
        if s.mock_hrms:
            return FakeHRMS()
        import os

        ep = HRMSEndpoints(leave_cancel=os.environ.get("HRMS_LEAVE_CANCEL_PATH", ""),
                           leave_types=os.environ.get("HRMS_LEAVE_TYPES_PATH", HRMSEndpoints.leave_types),
                           holidays=os.environ.get("HRMS_HOLIDAYS_PATH", HRMSEndpoints.holidays))
        return HttpHRMSClient(s.hrms_base_url, tenant_slug=s.hrms_tenant_slug, tenant_id=s.hrms_tenant_id,
                              timeout_s=s.hrms_timeout_s, max_retries=s.hrms_max_retries, endpoints=ep,
                              write_source=s.hrms_write_source, write_note=s.hrms_write_note)

    async def ready(self) -> bool:
        if self.settings.mock_hrms:
            return True
        ts, ok = self._ready_cache
        if time.monotonic() - ts < 30:
            return ok
        try:
            async with httpx.AsyncClient(timeout=3.0) as c:
                r = await c.get(self.settings.hrms_base_url.rstrip("/") + "/health")
                ok = r.status_code < 500
        except httpx.HTTPError:
            ok = False
        self._ready_cache = (time.monotonic(), ok)
        return ok


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    setup_tracing(settings)
    state = AppState(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        log.info("startup", mock_hrms=settings.mock_hrms, model=settings.gemini_live_model,
                 region=settings.gemini_location, prompt_version=PROMPT_VERSION,
                 grounding="vertex_ai_search" if settings.vertex_search_serving_config else "hrms_policy_api")
        # Event-loop watchdog, and the Google clients built once off the request path, so the first voice
        # session and the first policy question do not pay for it.
        background: list[asyncio.Task[None]] = [asyncio.create_task(monitor_loop_lag(state.loop_lag))]
        if settings.gemini_live_enabled and settings.google_cloud_project:
            background.append(asyncio.create_task(state.live_clients.warm()))
        if isinstance(state.policy_search, VertexAISearchPolicy):
            background.append(asyncio.create_task(state.policy_search.warm()))
        yield
        for t in background:
            t.cancel()
        shutdown_tracing()  # flush spans before Cloud Run's SIGKILL
        await state.hrms.aclose()

    app = FastAPI(title="Ziantrix VoiceHR", version="1.0.0", lifespan=lifespan,
                  docs_url=None if settings.is_production else "/docs", redoc_url=None)
    app.state.voicehr = state
    app.add_middleware(CORSMiddleware, allow_origins=settings.frontend_origins, allow_credentials=True,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type", "X-VHR-Slot"])

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        resp: Response = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        return resp

    # ------------------------------------------------------------ dependencies
    def cookie_name(slot: str | None) -> str:
        """Optional named slots let the split-screen demo hold an employee and a manager session at once."""
        if slot and slot.isalnum() and len(slot) <= 8:
            return f"{settings.session_cookie_name}_{slot}"
        return settings.session_cookie_name

    def current(request: Request) -> AuthSession:
        s = state.sessions.verify_cookie(request.cookies.get(cookie_name(request.headers.get("x-vhr-slot"))))
        if s is None:
            raise HTTPException(401, "Not logged in")
        return s

    Auth = Annotated[AuthSession, Depends(current)]

    def _map(exc: HRMSError) -> HTTPException:
        if isinstance(exc, HRMSAuthError):
            return HTTPException(401, "HR session expired")
        if isinstance(exc, HRMSForbiddenError):
            return HTTPException(403, exc.detail)
        if isinstance(exc, HRMSUnavailableError):
            return HTTPException(503, "HR system unavailable")
        return HTTPException(400 if exc.status < 500 else 502, exc.detail)

    # ------------------------------------------------------------------ health
    # Cloud Run's front end reserves paths ending in "z" (/healthz returns its own 404 there),
    # so /health and /ready are served as aliases for the deployed service.
    @app.get("/healthz")
    @app.get("/health")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    @app.get("/ready")
    async def readyz(response: Response) -> dict[str, Any]:
        ok = await state.ready()
        if not ok:
            response.status_code = 503
        return {"status": "ready" if ok else "degraded", "mock_hrms": settings.mock_hrms}

    @app.get("/api/config")
    async def public_config() -> dict[str, Any]:
        return {"mock_hrms": settings.mock_hrms, "model": settings.gemini_live_model,
                "region": settings.gemini_location, "voice_enabled": bool(settings.google_cloud_project),
                "grounding": "vertex_ai_search" if settings.vertex_search_serving_config else "hrms_policy_api",
                "prompt_version": PROMPT_VERSION, "ws_url": settings.public_ws_url or None,
                "privacy": privacy_config(settings)}

    # -------------------------------------------------------------------- auth
    class LoginBody(BaseModel):
        username: str = Field(min_length=1, max_length=120)
        password: str = Field(min_length=1, max_length=200)

    async def _login(username: str, password: str, response: Response, slot: str | None) -> dict[str, Any]:
        try:
            tokens = await state.hrms.login(username, password)
            profile = await state.hrms.get_profile(tokens.access_token)
        except HRMSAuthError as exc:
            raise HTTPException(401, "Incorrect username or password") from exc
        except HRMSError as exc:
            raise _map(exc) from exc
        tenant = settings.hrms_tenant_slug or profile.tenant_id or "default"
        user_hash = hash_id(f"{tenant}:{profile.employee_id}", settings.hash_salt.get_secret_value())
        sess = state.sessions.create(tenant=tenant, profile=profile, user_hash=user_hash, tokens=tokens,
                                     refresh=state.hrms.refresh)
        response.set_cookie(cookie_name(slot), state.sessions.cookie_value(sess.sid),
                            max_age=settings.session_ttl_s, httponly=True, secure=settings.cookie_secure,
                            samesite="lax", path="/")
        log.info("auth.login", user_hash=user_hash, tenant=tenant, role=sess.public()["role"])
        return sess.public()

    @app.post("/api/auth/login")
    async def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0]
        if not state.login_limiter.allow(ip):
            raise HTTPException(429, "Too many login attempts")
        return await _login(body.username, body.password, response, request.headers.get("x-vhr-slot"))

    @app.get("/api/auth/mock-users")
    async def mock_users() -> list[dict[str, str]]:
        if not settings.mock_hrms or not isinstance(state.hrms, FakeHRMS):
            raise HTTPException(404, "Not available")
        return [{"username": e.username, "name": e.name, "role": e.role, "language": e.preferred_language}
                for e in state.hrms.employees.values()]

    @app.post("/api/demo/reset")
    async def demo_reset(s: Auth) -> dict[str, str]:
        """Mock HRMS only: restore the seed data and clear the metrics bar, without a restart."""
        if not settings.mock_hrms or not isinstance(state.hrms, FakeHRMS):
            raise HTTPException(404, "Not available")
        await state.hrms.reset()
        state.metrics.reset()
        log.info("demo_reset", user=s.user_hash)
        return {"status": "ok"}

    class MockLoginBody(BaseModel):
        username: str = Field(min_length=1, max_length=40)

    @app.post("/api/auth/mock-login")
    async def mock_login(body: MockLoginBody, request: Request, response: Response) -> dict[str, Any]:
        if not settings.mock_hrms:
            raise HTTPException(404, "Not available")
        return await _login(body.username, FAKE_PASSWORD, response, request.headers.get("x-vhr-slot"))

    @app.post("/api/auth/logout")
    async def logout(request: Request, response: Response) -> dict[str, str]:
        name = cookie_name(request.headers.get("x-vhr-slot"))
        s = state.sessions.verify_cookie(request.cookies.get(name))
        if s:
            state.sessions.destroy(s.sid)
        response.delete_cookie(name, path="/")
        return {"status": "ok"}

    @app.get("/api/auth/me")
    async def me(s: Auth) -> dict[str, Any]:
        return s.public()

    @app.post("/api/voice/ticket")
    async def ticket(s: Auth) -> dict[str, Any]:
        return {"ticket": state.sessions.issue_ticket(s.sid, settings.ws_ticket_ttl_s), "path": "/ws/voice",
                "expires_in_s": settings.ws_ticket_ttl_s}

    # -------------------------------------------------------------- HR reads (UI)
    @app.get("/api/approvals")
    async def approvals(s: Auth) -> dict[str, Any]:
        if not s.profile.is_manager:
            raise HTTPException(403, "Managers only")
        try:
            reqs = await state.hrms.list_pending_approvals(await s.token())
        except HRMSError as exc:
            raise _map(exc) from exc
        return {"items": [r.model_dump(mode="json", include={
            "id", "employee_name", "leave_type_name", "start_date", "end_date", "days", "status", "reason",
            "is_half_day", "half_day_period"}) for r in reqs]}

    @app.get("/api/my/requests")
    async def my_requests(s: Auth) -> dict[str, Any]:
        try:
            reqs = await state.hrms.list_my_leave_requests(await s.token())
        except HRMSError as exc:
            raise _map(exc) from exc
        reqs.sort(key=lambda r: r.start_date, reverse=True)
        return {"items": [r.model_dump(mode="json", include={
            "id", "leave_type_name", "start_date", "end_date", "days", "status", "rejection_reason"})
            for r in reqs[:20]]}

    @app.get("/api/my/balances")
    async def my_balances(s: Auth) -> dict[str, Any]:
        try:
            bals = await state.hrms.get_leave_balances(await s.token())
        except HRMSError as exc:
            raise _map(exc) from exc
        return {"items": [b.model_dump(mode="json", include={
            "leave_type_name", "code", "available", "used", "pending", "total", "eligible"}) for b in bals]}

    @app.get("/api/audit")
    async def audit(s: Auth) -> dict[str, Any]:
        return {"items": state.audit.for_user(s.tenant, s.user_hash)}

    # ----------------------------------------------------------------- privacy
    @app.get("/api/privacy/my-data")
    async def my_data(s: Auth) -> JSONResponse:
        """Data access and portability: everything VoiceHR itself holds about the caller, as a JSON download."""
        log.info("privacy.access", event_type="audit", tenant=s.tenant, user_hash=s.user_hash)
        body = my_data_export(settings, profile=s.public(), user_hash=s.user_hash,
                              audit_records=state.audit.for_user(s.tenant, s.user_hash, limit=5000),
                              session_expires_at=s.expires_at)
        return JSONResponse(body, headers={"Content-Disposition": 'attachment; filename="voicehr-my-data.json"'})

    @app.post("/api/privacy/erase-details")
    async def erase_details(s: Auth) -> dict[str, Any]:
        """Erasure where the law allows it: remove the readable details VoiceHR keeps; the bare trail stays."""
        return {"status": "ok", "records_cleared": state.audit.erase_details(s.tenant, s.user_hash)}

    @app.get("/api/metrics/summary")
    @app.get("/metrics/summary")
    async def metrics_summary(s: Auth) -> dict[str, Any]:
        out = state.metrics.summary()
        out["event_loop"] = state.loop_lag.snapshot()
        if not s.profile.is_manager:  # employees only see aggregate numbers, never other sessions
            out.pop("recent_sessions", None)
        return out

    # ------------------------------------------------------------------- voice
    @app.websocket("/ws/voice")
    async def ws_voice(ws: WebSocket) -> None:
        await voice_endpoint(ws, settings=settings, sessions=state.sessions, deps=state.deps,
                             ws_limiter=state.ws_limiter, live_clients=state.live_clients)

    return app


app = create_app()
