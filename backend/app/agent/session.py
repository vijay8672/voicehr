"""One conversation: context, tools and HR notifications. It is transport-agnostic.

:class:`app.agent.live.LiveVoiceBridge` drives this from Gemini Live audio, and the test harness
drives it from scripted text turns. Both use exactly the same tool and confirmation code.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from google.genai import types

from app.agent.confirmation import PendingActionStore
from app.agent.context import AgentContext, DeviceLocation, Emit
from app.agent.reply_classifier import ReplyClassifier
from app.agent.tools import ToolExecutor
from app.agent.turns import TurnTracker
from app.core.calendar import IST, spoken_date
from app.grounding.policy_search import PolicySearch
from app.hrms.errors import HRMSError
from app.hrms.protocol import HRMSClient
from app.observability.audit import AuditLog
from app.observability.events import EventBus, timeline_step
from app.observability.metrics import MetricsRegistry, SessionMetrics
from app.security.auth import AuthSession

log = structlog.get_logger(__name__)


@dataclass
class Deps:
    """Process-wide singletons that a conversation needs."""

    hrms: HRMSClient
    audit: AuditLog
    bus: EventBus
    metrics: MetricsRegistry
    policy_search: PolicySearch
    reply_classifier: ReplyClassifier | None = None
    pending_ttl_s: float = 90.0
    tool_rate_per_min: int = 60
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(IST)
    status_poll_s: float = 10.0


class ConversationSession:
    def __init__(self, auth: AuthSession, deps: Deps, emit: Emit) -> None:
        self.id = f"vs_{secrets.token_hex(6)}"
        self.auth = auth
        self.deps = deps
        self.turns = TurnTracker()
        self.metrics = deps.metrics.start(SessionMetrics(self.id, auth.user_hash,
                                                         "manager" if auth.profile.is_manager else "employee"))
        self.ctx = AgentContext(
            session_id=self.id,
            tenant=auth.tenant,
            user=auth.profile,
            user_hash=auth.user_hash,
            token=auth.token,
            hrms=deps.hrms,
            turns=self.turns,
            pending=PendingActionStore(self.id, auth.user_hash, self.turns, ttl_s=deps.pending_ttl_s,
                                       classifier=deps.reply_classifier),
            audit=deps.audit,
            bus=deps.bus,
            metrics=self.metrics,
            policy_search=deps.policy_search,
            today=lambda: deps.now().date(),
            now=deps.now,
            emit=emit,
        )
        self.tools = ToolExecutor(self.ctx, rate_per_min=deps.tool_rate_per_min)
        self._announce: Callable[[str], Awaitable[None]] | None = None
        self._watch_task: asyncio.Task[None] | None = None
        self._known_status: dict[str, str] = {}

    # ------------------------------------------------------------------ tools
    async def handle_function_calls(self, calls: list[types.FunctionCall]) -> list[types.FunctionResponse]:
        """Run the calls of one ``tool_call`` message concurrently. Responses keep the request ids."""
        self.turns.model_activity()

        async def one(fc: types.FunctionCall) -> types.FunctionResponse:
            name = fc.name or ""
            try:
                result = await self.tools.execute(name, dict(fc.args or {}), fc.id)
            except Exception:
                log.exception("tool.crash", tool=name, session_id=self.id)
                result = {"status": "error", "error_code": "INTERNAL", "say": "Something went wrong. Nothing was submitted."}
            return types.FunctionResponse(id=fc.id, name=name, response=result)

        return list(await asyncio.gather(*(one(fc) for fc in calls)))

    def set_location(self, lat: float, lng: float, accuracy_m: float | None) -> None:
        if -90 <= lat <= 90 and -180 <= lng <= 180:
            self.ctx.location = DeviceLocation(lat, lng, accuracy_m)

    # -------------------------------------------------- HR outcome notifications
    def start_watch(self, announce: Callable[[str], Awaitable[None]]) -> None:
        """Announce manager decisions on requests this user submitted (in-process bus + HRMS polling)."""
        self._announce = announce
        self._watch_task = asyncio.create_task(self._watch(), name=f"watch-{self.id}")

    async def _watch(self) -> None:
        q = self.deps.bus.subscribe(self.ctx.tenant)
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=self.deps.status_poll_s)
                except TimeoutError:
                    ev = None
                if ev and ev.get("type") in ("leave_submitted", "leave_decided", "leave_withdrawn", "escalation"):
                    await self.ctx.emit({"type": "hr_event", "event": ev.get("type")})
                if self.ctx.submitted_request_ids and (ev is None or ev.get("type") == "leave_decided"):
                    await self._check_decisions()
        except asyncio.CancelledError:
            pass
        finally:
            self.deps.bus.unsubscribe(self.ctx.tenant, q)

    async def _check_decisions(self) -> None:
        try:
            mine = await self.deps.hrms.list_my_leave_requests(await self.ctx.token(), since=None)
        except HRMSError:
            return
        for r in mine:
            if r.id not in self.ctx.submitted_request_ids:
                continue
            prev = self._known_status.get(r.id, "PENDING")
            if r.status != prev and r.status in ("APPROVED", "REJECTED"):
                self._known_status[r.id] = r.status
                when = spoken_date(r.start_date)
                if r.status == "APPROVED":
                    news = f"Your {r.leave_type_name} for {when} was approved by your manager."
                else:
                    news = (f"Your {r.leave_type_name} for {when} was rejected by your manager"
                            f"{': ' + r.rejection_reason if r.rejection_reason else ''}.")
                await self.ctx.emit(timeline_step(f"decision-{r.id}", "notification",
                                                  f"Manager {r.status.lower()} the leave",
                                                  status="ok" if r.status == "APPROVED" else "error",
                                                  detail=f"request {r.id}"))
                if self._announce:
                    await self._announce(f"[HRMS update] {news} Tell the user in one short sentence.")

    async def close(self) -> None:
        if self._watch_task:
            self._watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watch_task
        self.ctx.pending.cancel_all()
        self.ctx.pending.close()
        self.deps.metrics.end(self.id)

    def transcript_summary(self, max_turns: int = 8) -> str:
        """Compact history for re-seeding a fresh Live session if resumption fails."""
        lines: list[str] = []
        for t in self.turns.user_turns[-max_turns:]:
            lines.append(f"User: {t.text.strip()[:200]}")
        last_model = [m for m in self.turns.model_turns if m.text.strip()][-max_turns:]
        for m in last_model[-3:]:
            lines.append(f"Assistant: {m.text.strip()[:200]}")
        pending = self.ctx.pending.awaiting()
        if pending:
            lines.append(f"Pending action awaiting yes/no: {pending.id}: {pending.readback}")
        return "\n".join(lines)


def tool_result_preview(result: dict[str, Any]) -> str:
    return str(result.get("status", ""))
