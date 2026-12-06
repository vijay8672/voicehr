"""VoiceHR sessions.

* After an HRMS login, the employee's JWT stays **server-side** in :class:`AuthSession`. The browser
  only gets an opaque, HMAC-signed, HttpOnly session cookie.
* WebSocket connections authenticate with that cookie (same origin), or with a single-use ticket
  that lives for 30 s. The browser gets the ticket over the cookie-authenticated REST API when the
  frontend runs on a different origin. Origin checks apply in both cases.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import structlog

from app.hrms.errors import HRMSAuthError
from app.hrms.models import TokenPair, UserProfile

log = structlog.get_logger(__name__)


def _jwt_exp(token: str) -> float | None:
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        exp = json.loads(base64.urlsafe_b64decode(part.encode())).get("exp")
        return float(exp) if exp else None
    except Exception:  # noqa: BLE001
        return None


@dataclass
class AuthSession:
    sid: str
    tenant: str
    profile: UserProfile
    user_hash: str
    created_at: float
    expires_at: float
    _tokens: TokenPair = field(repr=False)
    _refresh: Callable[[str], Awaitable[TokenPair]] | None = field(default=None, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    async def token(self) -> str:
        """Return a valid access token, refreshing it shortly before expiry if the HRMS issued a refresh token."""
        exp = _jwt_exp(self._tokens.access_token)
        if exp is not None and exp - time.time() < 60 and self._tokens.refresh_token and self._refresh:
            async with self._lock:
                exp = _jwt_exp(self._tokens.access_token)
                if exp is not None and exp - time.time() < 60:
                    try:
                        self._tokens = await self._refresh(self._tokens.refresh_token)
                    except HRMSAuthError:
                        log.info("auth.refresh_failed", user_hash=self.user_hash)
                        raise
        return self._tokens.access_token

    @property
    def is_expired(self) -> bool:
        return time.time() >= self.expires_at

    def public(self) -> dict[str, object]:
        return {
            "name": self.profile.name,
            "first_name": self.profile.first_name,
            "role": "manager" if self.profile.is_manager else self.profile.role,
            "is_manager": self.profile.is_manager,
            "preferred_language": self.profile.preferred_language,
            "tenant": self.tenant,
            "expires_at": int(self.expires_at),
        }


class SessionStore:
    def __init__(self, secret: str, ttl_s: int) -> None:
        if len(secret) < 32:
            raise ValueError("SESSION_SECRET must be at least 32 characters")
        self._key = secret.encode()
        self._ttl = ttl_s
        self._sessions: dict[str, AuthSession] = {}
        self._tickets: dict[str, tuple[str, float]] = {}

    # --------------------------------------------------------------- cookies
    def _sign(self, sid: str) -> str:
        return hmac.new(self._key, sid.encode(), hashlib.sha256).hexdigest()[:32]

    def cookie_value(self, sid: str) -> str:
        return f"{sid}.{self._sign(sid)}"

    def verify_cookie(self, value: str | None) -> AuthSession | None:
        if not value or "." not in value:
            return None
        sid, sig = value.rsplit(".", 1)
        if not hmac.compare_digest(sig, self._sign(sid)):
            return None
        s = self._sessions.get(sid)
        if s is None or s.is_expired:
            self._sessions.pop(sid, None)
            return None
        return s

    # --------------------------------------------------------------- sessions
    def create(
        self, *, tenant: str, profile: UserProfile, user_hash: str, tokens: TokenPair,
        refresh: Callable[[str], Awaitable[TokenPair]] | None,
    ) -> AuthSession:
        now = time.time()
        exp = _jwt_exp(tokens.access_token)
        expires = now + self._ttl
        if exp and not tokens.refresh_token:
            expires = min(expires, exp)
        s = AuthSession(sid=secrets.token_urlsafe(24), tenant=tenant, profile=profile, user_hash=user_hash,
                        created_at=now, expires_at=expires, _tokens=tokens, _refresh=refresh)
        self._sessions[s.sid] = s
        self._gc()
        return s

    def destroy(self, sid: str) -> None:
        self._sessions.pop(sid, None)

    def _gc(self) -> None:
        now = time.time()
        for sid in [k for k, v in self._sessions.items() if v.expires_at <= now]:
            self._sessions.pop(sid, None)
        for t in [k for k, (_, exp) in self._tickets.items() if exp <= now]:
            self._tickets.pop(t, None)

    # --------------------------------------------------------------- ws tickets
    def issue_ticket(self, sid: str, ttl_s: int) -> str:
        t = secrets.token_urlsafe(24)
        self._tickets[t] = (sid, time.time() + ttl_s)
        return t

    def redeem_ticket(self, ticket: str | None) -> AuthSession | None:
        if not ticket:
            return None
        entry = self._tickets.pop(ticket, None)  # single use
        if entry is None or entry[1] < time.time():
            return None
        s = self._sessions.get(entry[0])
        return s if s and not s.is_expired else None
