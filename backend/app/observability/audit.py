"""Append-only audit trail of executed writes and escalations.

Each record holds who (hashed user and tenant), what (action kind and a non-PII summary), when,
the pending_action_id, the HRMS response id, the latency and the language. Records are kept in
memory for the UI timeline and also emitted as structured ``audit`` log lines. In Cloud Run those
lines go to Cloud Logging, which is the durable store and can be routed to BigQuery with a log sink.
"""

from __future__ import annotations

import datetime as dt
import secrets
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import structlog

log = structlog.get_logger("audit")


@dataclass(frozen=True)
class AuditRecord:
    id: str
    at: str
    tenant: str
    user_hash: str
    session_id: str
    kind: str  # check_in | leave_request | approve_leave | ... | escalation
    status: str  # executed | failed | escalated
    pending_action_id: str | None
    hrms_ref: str | None
    latency_ms: float | None
    language: str
    confirmed_by: str | None = None  # rules | model | tap: how the user's "yes" was established
    detail: dict[str, Any] = field(default_factory=dict)  # display-safe summary for the owner's own UI


class AuditLog:
    def __init__(self, maxlen: int = 5000) -> None:
        self._records: deque[AuditRecord] = deque(maxlen=maxlen)

    def append(
        self, *, tenant: str, user_hash: str, session_id: str, kind: str, status: str,
        pending_action_id: str | None = None, hrms_ref: str | None = None, latency_ms: float | None = None,
        language: str = "und", detail: dict[str, Any] | None = None, confirmed_by: str | None = None,
    ) -> AuditRecord:
        rec = AuditRecord(
            id=f"AUD-{secrets.token_hex(4).upper()}", at=dt.datetime.now(dt.UTC).isoformat(), tenant=tenant,
            user_hash=user_hash, session_id=session_id, kind=kind, status=status,
            pending_action_id=pending_action_id, hrms_ref=hrms_ref, latency_ms=latency_ms, language=language,
            confirmed_by=confirmed_by, detail=detail or {},
        )
        self._records.append(rec)
        # The log line carries no detail payload (it may hold names/dates): ids and codes only.
        log.info("audit", event_type="audit", kind=kind, status=status, tenant=tenant, user_hash=user_hash,
                 session_id=session_id, pending_action_id=pending_action_id, hrms_ref=hrms_ref,
                 ms=latency_ms, lang=language, confirmed_by=confirmed_by, audit_id=rec.id)
        return rec

    def for_user(self, tenant: str, user_hash: str, limit: int = 50) -> list[dict[str, Any]]:
        out = [asdict(r) for r in reversed(self._records) if r.tenant == tenant and r.user_hash == user_hash]
        return out[:limit]

    def erase_details(self, tenant: str, user_hash: str) -> int:
        """Drop the display summaries (dates, names) of one person's records; keep the trail itself.

        The trail (who, what kind, when, status, HRMS reference) is kept for its retention period: it is
        the evidence of what was submitted on the person's behalf (DPDP Rule 6(1)(e); GDPR Art. 17(3)(b),(e)).
        """
        n = 0
        for i, r in enumerate(self._records):
            if r.tenant == tenant and r.user_hash == user_hash and r.detail:
                self._records[i] = replace(r, detail={})
                n += 1
        log.info("privacy.erase_details", event_type="audit", tenant=tenant, user_hash=user_hash, records=n)
        return n

    def for_tenant(self, tenant: str, limit: int = 100) -> list[dict[str, Any]]:
        return [asdict(r) for r in reversed(self._records) if r.tenant == tenant][:limit]
