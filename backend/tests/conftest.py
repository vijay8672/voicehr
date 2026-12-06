from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from app.agent.confirmation import PendingStatus
from app.agent.session import ConversationSession, Deps
from app.config import Settings
from app.core.calendar import IST
from app.grounding.policy_search import NoPolicySearch
from app.hrms.fake import FAKE_PASSWORD, FakeHRMS
from app.observability.audit import AuditLog
from app.observability.events import EventBus
from app.observability.metrics import MetricsRegistry
from app.security.auth import SessionStore
from app.security.redact import hash_id

# Tests are hermetic: a developer's local backend/.env (project id, origins, search config) must not leak in.
Settings.model_config["env_file"] = None

# Thursday 3 December 2026, 10:00 IST: a fixed "today" for deterministic tests.
NOW = dt.datetime(2026, 12, 3, 10, 0, tzinfo=IST)
TODAY = NOW.date()


def fixed_now() -> dt.datetime:
    return NOW


@pytest.fixture
def fake() -> FakeHRMS:
    return FakeHRMS(clock=fixed_now)


@pytest.fixture
def deps(fake: FakeHRMS) -> Deps:
    return Deps(hrms=fake, audit=AuditLog(), bus=EventBus(), metrics=MetricsRegistry(),
                policy_search=NoPolicySearch(), now=fixed_now, status_poll_s=0.05)


class Harness:
    """Scripted text-turn simulation of a conversation.

    The test plays both the user (``user``) and the model's decisions (``call``, ``say``). The
    server-side code under test is exactly what runs behind Gemini Live: tools, validation and
    the confirmation state machine.
    """

    def __init__(self, conv: ConversationSession, events: list[dict[str, Any]]) -> None:
        self.conv = conv
        self.events = events

    def user(self, text: str) -> None:
        self.conv.turns.user_text(text)

    async def call(self, name: str, **args: Any) -> dict[str, Any]:
        self.conv.turns.model_activity()
        return await self.conv.tools.execute(name, args, call_id=name)

    def say(self, text: str = "") -> None:
        self.conv.turns.model_text(text)
        self.conv.turns.model_turn_complete()

    async def prepare_and_readback(self, name: str, **args: Any) -> dict[str, Any]:
        res = await self.call(name, **args)
        self.say(res.get("readback") or res.get("message", ""))
        return res

    def pending_status(self, pid: str) -> PendingStatus:
        a = self.conv.ctx.pending.get(pid)
        assert a is not None
        return a.status

    def timeline(self, kind: str | None = None) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("type") == "timeline" and (kind is None or e["kind"] == kind)]


@pytest.fixture
def make_harness(fake: FakeHRMS, deps: Deps):
    store = SessionStore("x" * 40, 3600)

    async def _make(username: str) -> Harness:
        tokens = await fake.login(username, FAKE_PASSWORD)
        profile = await fake.get_profile(tokens.access_token)
        auth = store.create(tenant="demo", profile=profile, user_hash=hash_id(profile.employee_id, "salt"),
                            tokens=tokens, refresh=None)
        events: list[dict[str, Any]] = []

        async def emit(e: dict[str, Any]) -> None:
            events.append(e)

        return Harness(ConversationSession(auth, deps, emit), events)

    return _make
