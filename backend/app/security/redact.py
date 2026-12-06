"""PII and secret redaction for logs. Logs carry a hashed user id, never names, ids, tokens or audio."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import MutableMapping
from typing import Any

_SENSITIVE_KEYS = re.compile(
    r"(pass(word)?|secret|token|jwt|authorization|cookie|api[_-]?key|audio|pcm|transcript|utterance|"
    r"email|phone|name|employee_id|user_id|username|reason|notes|summary|readback|text)$",
    re.IGNORECASE,
)
_SAFE_KEYS = {"event", "event_type", "tool", "tool_name", "status", "kind", "reason_code", "reason_codes",
              "session_id", "user_hash", "tenant", "level", "timestamp", "logger", "ms", "lang", "path", "method"}

_JWT = re.compile(r"eyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]{5,}")
_BEARER = re.compile(r"(?i)bearer\s+[\w\-.~+/]+=*")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_FAKE_TOKEN = re.compile(r"fake\.[\w-]{16,}")


def hash_id(value: str, salt: str) -> str:
    """Stable, non-reversible pseudonym for correlating one user's events in logs."""
    return hmac.new(salt.encode(), value.encode(), hashlib.sha256).hexdigest()[:12]


def scrub(text: str, extra_terms: tuple[str, ...] = ()) -> str:
    """Redact secrets and obvious PII from free text."""
    t = _JWT.sub("[jwt]", text)
    t = _BEARER.sub("Bearer [redacted]", t)
    t = _FAKE_TOKEN.sub("[token]", t)
    t = _EMAIL.sub("[email]", t)
    t = _PHONE.sub("[phone]", t)
    for term in extra_terms:
        if term and len(term) >= 3:
            t = re.sub(re.escape(term), "[name]", t, flags=re.IGNORECASE)
    return t


def redact_value(key: str, value: Any) -> Any:
    if key in _SAFE_KEYS:
        return scrub(value) if isinstance(value, str) else value
    if _SENSITIVE_KEYS.search(key):
        if isinstance(value, (bytes, bytearray)):
            return f"[{len(value)} bytes]"
        if isinstance(value, str):
            return f"[redacted len={len(value)}]"
        return "[redacted]"
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {k: redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(key, v) for v in value]
    return value


def structlog_redactor(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """structlog processor that applies :func:`redact_value` to every field."""
    for k in list(event_dict.keys()):
        event_dict[k] = redact_value(k, event_dict[k])
    return event_dict
