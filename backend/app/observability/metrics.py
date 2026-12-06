"""Per-session and process-wide metrics for the demo dashboard (``GET /metrics/summary``)."""

from __future__ import annotations

import statistics
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 1)
    qs = statistics.quantiles(sorted(values), n=100, method="inclusive")
    return round(qs[int(p) - 1], 1)


@dataclass
class SessionMetrics:
    session_id: str
    user_hash: str
    role: str
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    user_turns: int = 0
    model_turns: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    successful_writes: int = 0
    clarifications: int = 0
    out_of_policy: int = 0
    escalations: int = 0
    interruptions: int = 0
    reconnects: int = 0
    ttfa_ms: list[float] = field(default_factory=list)  # server: end of speech -> first model audio sent
    client_ttfa_ms: list[float] = field(default_factory=list)  # browser: end of speech -> answer audible
    tool_ms: dict[str, list[float]] = field(default_factory=dict)
    audio_in_s: float = 0.0
    audio_out_s: float = 0.0
    audio_frames_dropped: int = 0  # mic frames dropped because Gemini's socket was backed up
    confirm_decisions: Counter[str] = field(default_factory=Counter)  # rules | model | tap -> replies judged
    confirm_model_ms: list[float] = field(default_factory=list)
    confirm_model_errors: int = 0
    prompt_tokens: int = 0
    response_tokens: int = 0
    languages: Counter[str] = field(default_factory=Counter)

    def record_tool(self, name: str, ms: float, *, ok: bool) -> None:
        self.tool_calls += 1
        if not ok:
            self.tool_errors += 1
        self.tool_ms.setdefault(name, []).append(ms)

    def record_usage(self, prompt: int | None, response: int | None) -> None:
        self.prompt_tokens += prompt or 0
        self.response_tokens += response or 0

    @property
    def duration_s(self) -> float:
        return round((self.ended_at or time.monotonic()) - self.started_at, 1)

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "role": self.role,
            "duration_s": self.duration_s,
            "user_turns": self.user_turns,
            "model_turns": self.model_turns,
            "tool_calls": self.tool_calls,
            "tool_errors": self.tool_errors,
            "successful_writes": self.successful_writes,
            "clarifications": self.clarifications,
            "out_of_policy": self.out_of_policy,
            "escalations": self.escalations,
            "interruptions": self.interruptions,
            "reconnects": self.reconnects,
            "ttfa_ms_p50": _pct(self.ttfa_ms, 50),
            "ttfa_ms_p95": _pct(self.ttfa_ms, 95),
            "ttfa_ms_last": round(self.ttfa_ms[-1], 1) if self.ttfa_ms else None,
            "client_ttfa_ms_p50": _pct(self.client_ttfa_ms, 50),
            "client_ttfa_ms_p95": _pct(self.client_ttfa_ms, 95),
            "audio_in_s": round(self.audio_in_s, 1),
            "audio_out_s": round(self.audio_out_s, 1),
            "audio_frames_dropped": self.audio_frames_dropped,
            "confirm_decisions": dict(self.confirm_decisions),
            "confirm_model_ms_p50": _pct(self.confirm_model_ms, 50),
            "confirm_model_errors": self.confirm_model_errors,
            "prompt_tokens": self.prompt_tokens,
            "response_tokens": self.response_tokens,
            "languages": dict(self.languages),
        }


class MetricsRegistry:
    """Keeps active sessions plus the last N finished ones (enough for a demo dashboard)."""

    def __init__(self, keep_finished: int = 500) -> None:
        self.active: dict[str, SessionMetrics] = {}
        self.finished: deque[SessionMetrics] = deque(maxlen=keep_finished)

    def reset(self) -> None:
        """Forget finished sessions (demo reset). Live sessions keep counting."""
        self.finished.clear()

    def start(self, m: SessionMetrics) -> SessionMetrics:
        self.active[m.session_id] = m
        return m

    def end(self, session_id: str) -> None:
        m = self.active.pop(session_id, None)
        if m:
            m.ended_at = time.monotonic()
            self.finished.append(m)

    def summary(self) -> dict[str, Any]:
        all_m = list(self.finished) + list(self.active.values())
        ttfa = [v for m in all_m for v in m.ttfa_ms]
        client_ttfa = [v for m in all_m for v in m.client_ttfa_ms]
        tool_ms: dict[str, list[float]] = {}
        for m in all_m:
            for k, v in m.tool_ms.items():
                tool_ms.setdefault(k, []).extend(v)
        langs: Counter[str] = Counter()
        decisions: Counter[str] = Counter()
        for m in all_m:
            langs.update(m.languages)
            decisions.update(m.confirm_decisions)
        confirm_ms = [v for m in all_m for v in m.confirm_model_ms]
        total = len(all_m)
        return {
            "sessions_total": total,
            "sessions_active": len(self.active),
            "turns": sum(m.user_turns for m in all_m),
            "tool_calls": sum(m.tool_calls for m in all_m),
            "tool_errors": sum(m.tool_errors for m in all_m),
            "successful_writes": sum(m.successful_writes for m in all_m),
            "clarifications": sum(m.clarifications for m in all_m),
            "out_of_policy": sum(m.out_of_policy for m in all_m),
            "escalations": sum(m.escalations for m in all_m),
            "interruptions": sum(m.interruptions for m in all_m),
            "ttfa_ms_p50": _pct(ttfa, 50),
            "ttfa_ms_p95": _pct(ttfa, 95),
            "client_ttfa_ms_p50": _pct(client_ttfa, 50),
            "client_ttfa_ms_p95": _pct(client_ttfa, 95),
            "tool_ms_p50": {k: _pct(v, 50) for k, v in tool_ms.items()},
            "confirm_decisions": dict(decisions),
            "confirm_model_ms_p50": _pct(confirm_ms, 50),
            "confirm_model_ms_p95": _pct(confirm_ms, 95),
            "confirm_model_errors": sum(m.confirm_model_errors for m in all_m),
            "session_seconds_total": round(sum(m.duration_s for m in all_m), 1),
            "audio_in_s": round(sum(m.audio_in_s for m in all_m), 1),
            "audio_out_s": round(sum(m.audio_out_s for m in all_m), 1),
            "prompt_tokens": sum(m.prompt_tokens for m in all_m),
            "response_tokens": sum(m.response_tokens for m in all_m),
            "languages": dict(langs),
            "recent_sessions": [m.snapshot() for m in list(all_m)[-10:]],
        }
