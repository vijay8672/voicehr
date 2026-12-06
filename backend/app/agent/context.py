"""Per-conversation context shared by the tool executor and the voice gateway."""

from __future__ import annotations

import datetime as dt
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent.confirmation import PendingActionStore
from app.agent.turns import TurnTracker
from app.grounding.policy_search import PolicySearch
from app.hrms.models import UserProfile
from app.hrms.protocol import HRMSClient
from app.observability.audit import AuditLog
from app.observability.events import EventBus
from app.observability.metrics import SessionMetrics

Emit = Callable[[dict[str, Any]], Awaitable[None]]


async def _noop_emit(_: dict[str, Any]) -> None:
    return None


@dataclass
class DeviceLocation:
    """Optional, user-consented browser geolocation, attached to attendance writes."""

    lat: float
    lng: float
    accuracy_m: float | None = None

    @property
    def coordinates(self) -> str:
        return f"{self.lat:.6f},{self.lng:.6f}"


@dataclass
class AgentContext:
    session_id: str
    tenant: str
    user: UserProfile
    user_hash: str
    token: Callable[[], Awaitable[str]]
    hrms: HRMSClient
    turns: TurnTracker
    pending: PendingActionStore
    audit: AuditLog
    bus: EventBus
    metrics: SessionMetrics
    policy_search: PolicySearch
    today: Callable[[], dt.date]
    now: Callable[[], dt.datetime]
    emit: Emit = _noop_emit
    location: DeviceLocation | None = None
    submitted_request_ids: set[str] = field(default_factory=set)

    @property
    def is_manager(self) -> bool:
        return self.user.is_manager or self.user.role.lower() in ("manager", "approver", "hr", "admin")

    @property
    def language(self) -> str:
        last = self.turns.last_user_turn
        return last.lang.value if last else "und"
