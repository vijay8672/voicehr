"""The event-loop watchdog must notice a synchronous call that holds the loop."""

import asyncio
import contextlib
import time

from app.observability.loop_monitor import LoopLagStats, monitor_loop_lag


async def test_blocking_call_is_recorded_as_stall() -> None:
    stats = LoopLagStats()
    task = asyncio.create_task(monitor_loop_lag(stats, interval_s=0.02, warn_ms=50))
    await asyncio.sleep(0.1)
    time.sleep(0.2)  # noqa: ASYNC251 - deliberately block the loop, like a synchronous SDK call would
    await asyncio.sleep(0.1)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    snap = stats.snapshot()
    assert snap["stalls"] >= 1 and snap["max_lag_ms"] >= 150
    assert stats.samples >= 3
