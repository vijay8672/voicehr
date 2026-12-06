"""Event-loop lag watchdog.

Every voice stream in this process shares one asyncio loop. Any synchronous call that holds it (a blocking
SDK call, a CPU-heavy parse) freezes every live conversation at once: agent audio stops mid-sentence and
the user's speech is not forwarded. This watchdog measures how late a periodic timer fires, logs a
warning when the loop was held longer than ``warn_ms``, and keeps counters for ``/metrics/summary``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import structlog

log = structlog.get_logger(__name__)


@dataclass
class LoopLagStats:
    samples: int = 0
    stalls: int = 0  # timer fired more than warn_ms late
    max_lag_ms: float = 0.0
    recent_ms: list[float] = field(default_factory=list)  # last 240 samples (about 1 minute)

    def record(self, lag_ms: float, *, stalled: bool) -> None:
        self.samples += 1
        self.stalls += stalled
        self.max_lag_ms = max(self.max_lag_ms, lag_ms)
        self.recent_ms.append(lag_ms)
        del self.recent_ms[:-240]

    def snapshot(self) -> dict[str, float | int]:
        recent = sorted(self.recent_ms)
        p99 = recent[min(len(recent) - 1, int(len(recent) * 0.99))] if recent else 0.0
        return {"samples": self.samples, "stalls": self.stalls, "max_lag_ms": round(self.max_lag_ms, 1),
                "recent_p99_ms": round(p99, 1)}


async def monitor_loop_lag(stats: LoopLagStats, *, interval_s: float = 0.25, warn_ms: float = 100.0) -> None:
    while True:
        start = time.perf_counter()
        await asyncio.sleep(interval_s)
        lag_ms = max(0.0, (time.perf_counter() - start - interval_s) * 1000)
        stalled = lag_ms > warn_ms
        stats.record(lag_ms, stalled=stalled)
        if stalled:
            log.warning("event_loop.stalled", lag_ms=round(lag_ms, 1))
