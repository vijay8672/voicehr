"""In-process event bus plus UI event helpers.

The bus fans out tenant-scoped HR events to live sessions on the same instance (Cloud Run runs
max-instances=1 for the demo; see ARCHITECTURE.md). Examples:

* ``leave_submitted``: the manager's page refreshes its approvals list immediately.
* ``leave_decided``: the employee's voice session announces the outcome.

Sessions also poll the HRMS, so cross-instance or real-HRMS changes still arrive (within seconds).
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from typing import Any

import structlog

log = structlog.get_logger(__name__)


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def subscribe(self, tenant: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subs[tenant].add(q)
        return q

    def unsubscribe(self, tenant: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs[tenant].discard(q)

    def publish(self, tenant: str, event: dict[str, Any]) -> None:
        event = {**event, "ts": time.time()}
        for q in list(self._subs[tenant]):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                log.warning("eventbus.drop", event_type=event.get("type"))


def timeline_step(
    step_id: str, kind: str, title: str, *, status: str = "ok", detail: str = "", ms: float | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A UI ActionTimeline entry.

    kind: heard | intent | tool | confirmation | hrms_write | notification | escalation | error | system
    status: running | ok | waiting | error | cancelled
    """
    out: dict[str, Any] = {"type": "timeline", "id": step_id, "kind": kind, "title": title, "status": status,
                           "detail": detail, "ts": time.time()}
    if ms is not None:
        out["ms"] = round(ms, 1)
    if data:
        out["data"] = data
    return out
