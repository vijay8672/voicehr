"""In-memory token buckets (single-instance demo deployment; swap for Redis/Memorystore to scale out)."""

from __future__ import annotations

import time
from collections.abc import Callable


class TokenBucket:
    def __init__(self, capacity: int, *, per_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.capacity = float(capacity)
        self.rate = capacity / per_seconds
        self._clock = clock
        self._tokens = float(capacity)
        self._last = clock()

    def take(self, n: float = 1.0) -> bool:
        now = self._clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
        self._last = now
        if self._tokens >= n:
            self._tokens -= n
            return True
        return False


class KeyedRateLimiter:
    """One bucket per key (e.g. hashed user id or client IP)."""

    def __init__(self, capacity: int, *, per_seconds: float = 60.0, max_keys: int = 10000) -> None:
        self.capacity = capacity
        self.per_seconds = per_seconds
        self.max_keys = max_keys
        self._buckets: dict[str, TokenBucket] = {}

    def allow(self, key: str) -> bool:
        b = self._buckets.get(key)
        if b is None:
            if len(self._buckets) >= self.max_keys:
                self._buckets.pop(next(iter(self._buckets)))
            b = self._buckets[key] = TokenBucket(self.capacity, per_seconds=self.per_seconds)
        return b.take()
